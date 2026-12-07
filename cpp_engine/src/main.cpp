// JSON and its dependencies are built from the vendored headers.
#define BOOST_ALL_NO_LIB
#include <boost/json.hpp>
#include <boost/json/src.hpp>
#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <complex>
#include <cstdint>
#include <functional>
#include <future>
#include <iomanip>
#include <iostream>
#include <limits>
#include <map>
#include <memory>
#include <numeric>
#include <optional>
#include <random>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <tuple>
#include <unordered_map>
#include <utility>
#include <vector>

namespace bj = boost::json;
using Clock = std::chrono::steady_clock;

static constexpr double INF = 1e100;
static constexpr double EPS = 1e-9;
static constexpr const char* ENGINE_VERSION = "cpp-native-nsga2-2.0.8";

// Progress is an optional line-oriented side channel on stdout.  It is emitted
// only when the request carries a progress_id; the final line remains the
// unchanged result JSON object consumed by every legacy caller.
static thread_local std::string active_progress_id;
static int active_rolling_index=-1,active_rolling_total=0;
static void emit_progress(const std::string& stage,int completed,int total,const std::string& label){
    if(active_progress_id.empty())return;
    bj::object event{{"event","progress"},{"progress_id",active_progress_id},{"stage",stage},{"stage_label",label},{"completed_units",completed},{"total_units",std::max(1,total)}};
    if(active_rolling_index>=0){event["rolling_index"]=active_rolling_index;event["rolling_total"]=active_rolling_total;}
    std::cout<<bj::serialize(event)<<"\n"<<std::flush;
}

static double num(const bj::object& o, const char* key, double fallback = 0.0) {
    auto it = o.find(key); if (it == o.end() || it->value().is_null()) return fallback;
    const auto& v = it->value();
    if (v.is_double()) return v.as_double();
    if (v.is_int64()) return static_cast<double>(v.as_int64());
    if (v.is_uint64()) return static_cast<double>(v.as_uint64());
    return fallback;
}
static int integer(const bj::object& o, const char* key, int fallback = 0) {
    return static_cast<int>(std::llround(num(o,key,fallback)));
}
static bool boolean(const bj::object& o, const char* key, bool fallback=false) {
    auto it=o.find(key); if(it==o.end()) return fallback; const auto& v=it->value(); return v.is_bool()?v.as_bool():fallback;
}
static std::string str(const bj::object& o, const char* key, const std::string& fallback = "") {
    auto it=o.find(key); if(it==o.end() || !it->value().is_string()) return fallback; return std::string(it->value().as_string());
}
static const bj::object& obj(const bj::object& o, const char* key) {
    auto it=o.find(key); if(it==o.end() || !it->value().is_object()) throw std::runtime_error(std::string("missing object: ")+key); return it->value().as_object();
}
static const bj::array& arr(const bj::object& o, const char* key) {
    auto it=o.find(key); if(it==o.end() || !it->value().is_array()) throw std::runtime_error(std::string("missing array: ")+key); return it->value().as_array();
}
static std::vector<double> nums(const bj::array& a) {
    std::vector<double> out; out.reserve(a.size());
    for (const auto& v:a) {
        if(v.is_double()) out.push_back(v.as_double()); else if(v.is_int64()) out.push_back((double)v.as_int64()); else if(v.is_uint64()) out.push_back((double)v.as_uint64()); else out.push_back(0.0);
    }
    return out;
}
static bj::array to_json(const std::vector<double>& v) { bj::array a; a.reserve(v.size()); for(double x:v) a.push_back(x); return a; }
static bj::array to_json(const std::vector<int>& v) { bj::array a; a.reserve(v.size()); for(int x:v) a.push_back(x); return a; }
static bj::value nullable(const std::optional<double>& v) { return v?bj::value(*v):bj::value(nullptr); }
static bj::value nullable(const std::optional<int>& v) { return v?bj::value(*v):bj::value(nullptr); }
static bj::array to_json(const std::vector<std::optional<double>>& v) { bj::array a; a.reserve(v.size()); for(const auto&x:v) a.push_back(nullable(x)); return a; }
static bj::array to_json(const std::vector<std::optional<int>>& v) { bj::array a; a.reserve(v.size()); for(const auto&x:v) a.push_back(nullable(x)); return a; }
static bj::array to_json_prefix(const std::vector<double>& v,int n) { bj::array a; n=std::max(0,std::min(n,(int)v.size())); a.reserve(n); for(int i=0;i<n;++i) a.push_back(v[i]); return a; }
static bj::array to_json_prefix(const std::vector<std::optional<double>>& v,int n) { bj::array a; n=std::max(0,std::min(n,(int)v.size())); a.reserve(n); for(int i=0;i<n;++i) a.push_back(nullable(v[i])); return a; }
static bj::array to_json_prefix(const std::vector<std::optional<int>>& v,int n) { bj::array a; n=std::max(0,std::min(n,(int)v.size())); a.reserve(n); for(int i=0;i<n;++i) a.push_back(nullable(v[i])); return a; }
static double clampd(double x,double lo,double hi){return std::max(lo,std::min(hi,x));}

#include "parallel_runtime.hpp"

struct Bus { int id{}; double p_load{}, q_load{}, vmin{0.95}, vmax{1.05}; };
struct Branch { std::string id; int from{}, to{}; double r{}, x{}, smax_mva{}; };
struct Renewable { std::string id,kind; int bus{}; double rated{}, om{}; std::vector<double> available; };
struct Electrolyzer {
    std::string id,kind; int bus{}; std::vector<double> p_bp,h_bp;
    double ru{},rd{}, startup_ramp{},shutdown_ramp{},startup_cost{},shutdown_cost{},om{},ramp_cost{};
    int min_up{1},min_down{1},initial_on{0},initial_duration{24}; double initial_power{};
};
struct Hydrogen {
    int bus{}; std::vector<double> demand; double smin{},smax{},sinit{},sterm{}; double chmax{},dismax{},eta_ch{1},eta_dis{1},loss{},decay{1}; double comp_ch{},comp_dis{},short_pen{},vent_pen{};
    int midnight_index{-1};
    double midnight_min{};
};
struct Grid { std::vector<double> buy,sell; double import_limit{},export_limit{},q_limit{}; };
struct Scenario {
    std::string name; int periods{}; double dt{1.0},sbase_kva{},vbase_kv{},slack_v{1.04}; int slack{};
    double planning_vmin{0.958},planning_vmax{1.048},validation_vmin{0.95},validation_vmax{1.05};
    double curtail_penalty{0.3},voltage_penalty{35.0};
    std::vector<std::string> labels; std::vector<Bus>buses; std::vector<Branch>branches; std::vector<double> load_mult;
    std::vector<Renewable> renewables; std::vector<Electrolyzer> elys; Hydrogen h2; Grid grid;
    std::unordered_map<int,int> bus_index; std::unordered_map<int,std::vector<int>> children_branches; std::unordered_map<int,int> parent_branch;
    std::vector<int> topology_desc,topology_asc; double zbase{};
};

static Scenario parse_scenario(const bj::object& root) {
    Scenario s; s.name=str(root,"name","scenario");
    const auto& base=obj(root,"base"); s.sbase_kva=num(base,"s_base_mva",100.0)*1000.0; s.vbase_kv=num(base,"v_base_kv",12.66); s.slack=integer(base,"slack_bus",1);
    const auto& time=obj(root,"time"); s.periods=integer(time,"periods",24); s.dt=num(time,"step_hours",1.0);
    if(auto it=time.find("labels");it!=time.end()&&it->value().is_array()) for(const auto&v:it->value().as_array()) s.labels.push_back(v.is_string()?std::string(v.as_string()):"");
    if((int)s.labels.size()!=s.periods){s.labels.clear();for(int t=0;t<s.periods;++t){std::ostringstream q;q<<std::setw(2)<<std::setfill('0')<<t<<":00";s.labels.push_back(q.str());}}
    for(const auto&v:arr(root,"buses")){const auto&o=v.as_object(); Bus b; b.id=integer(o,"id");b.p_load=num(o,"p_load_kw");b.q_load=num(o,"q_load_kvar");b.vmin=num(o,"v_min_pu",.95);b.vmax=num(o,"v_max_pu",1.05);s.bus_index[b.id]=(int)s.buses.size();s.buses.push_back(b);}    
    for(const auto&v:arr(root,"branches")){const auto&o=v.as_object();Branch b; b.id=str(o,"id");b.from=integer(o,"from_bus");b.to=integer(o,"to_bus");b.r=num(o,"r_ohm");b.x=num(o,"x_ohm");b.smax_mva=num(o,"s_max_mva");int idx=(int)s.branches.size();s.branches.push_back(b);s.children_branches[b.from].push_back(idx);s.parent_branch[b.to]=idx;}
    s.load_mult=nums(arr(root,"load_multiplier")); if((int)s.load_mult.size()!=s.periods) throw std::runtime_error("load_multiplier length mismatch");
    for(const auto&v:arr(root,"renewables")){const auto&o=v.as_object();Renewable r;r.id=str(o,"id");r.kind=str(o,"kind");r.bus=integer(o,"bus");r.rated=num(o,"rated_kw");r.om=num(o,"om_yuan_per_kwh");r.available=nums(arr(o,"available_kw"));if((int)r.available.size()!=s.periods)throw std::runtime_error("renewable length mismatch");for(double&x:r.available)x=clampd(x,0,r.rated);s.renewables.push_back(std::move(r));}
    for(const auto&v:arr(root,"electrolyzers")){const auto&o=v.as_object();Electrolyzer e;e.id=str(o,"id");e.kind=str(o,"kind");e.bus=integer(o,"bus");for(const auto&p:arr(o,"breakpoints")){const auto&q=p.as_object();e.p_bp.push_back(num(q,"p_kw"));e.h_bp.push_back(num(q,"h2_kgph"));}e.ru=num(o,"ramp_up_kw_per_h",1e9);e.rd=num(o,"ramp_down_kw_per_h",1e9);e.min_up=integer(o,"min_up_periods",1);e.min_down=integer(o,"min_down_periods",1);e.initial_on=integer(o,"initial_on",0);e.initial_power=num(o,"initial_power_kw",0);e.initial_duration=integer(o,"initial_state_duration_periods",24);e.startup_ramp=num(o,"startup_ramp_limit_kw",e.p_bp.empty()?0:e.p_bp.back());e.shutdown_ramp=num(o,"shutdown_ramp_limit_kw",e.p_bp.empty()?0:e.p_bp.back());e.startup_cost=num(o,"startup_cost_yuan");e.shutdown_cost=num(o,"shutdown_cost_yuan");e.om=num(o,"om_yuan_per_kwh");e.ramp_cost=num(o,"ramp_cost_yuan_per_kw");s.elys.push_back(std::move(e));}
    const auto&h=obj(root,"hydrogen");s.h2.bus=integer(h,"storage_bus");s.h2.demand=nums(arr(h,"demand_kgph"));s.h2.smin=num(h,"storage_min_kg");s.h2.smax=num(h,"storage_max_kg");s.h2.sinit=num(h,"storage_initial_kg");s.h2.sterm=num(h,"storage_terminal_min_kg");s.h2.chmax=num(h,"charge_max_kgph");s.h2.dismax=num(h,"discharge_max_kgph");s.h2.eta_ch=num(h,"charge_efficiency",1);s.h2.eta_dis=num(h,"discharge_efficiency",1);s.h2.loss=num(h,"hourly_loss_fraction",0);s.h2.decay=std::pow(std::max(0.0,1.0-s.h2.loss),s.dt);s.h2.comp_ch=num(h,"compressor_charge_kwh_per_kg",0);s.h2.comp_dis=num(h,"compressor_discharge_kwh_per_kg",0);s.h2.short_pen=num(h,"shortage_penalty_yuan_per_kg",0);s.h2.vent_pen=num(h,"vent_penalty_yuan_per_kg",0);
    const auto&g=obj(root,"grid");s.grid.buy=nums(arr(g,"buy_price_yuan_per_kwh"));s.grid.sell=nums(arr(g,"sell_price_yuan_per_kwh"));s.grid.import_limit=num(g,"import_limit_kw",1e9);s.grid.export_limit=num(g,"export_limit_kw",1e9);s.grid.q_limit=num(g,"reactive_limit_kvar",1e9);
    if(auto it=root.find("objective");it!=root.end()&&it->value().is_object()){const auto&o=it->value().as_object();s.curtail_penalty=num(o,"curtailment_penalty_yuan_per_kwh",.3);s.voltage_penalty=num(o,"voltage_deviation_penalty_yuan_per_pu2h",35);}
    if(auto it=root.find("model");it!=root.end()&&it->value().is_object()){const auto&o=it->value().as_object();s.slack_v=num(o,"slack_voltage_pu",1.04);s.planning_vmin=num(o,"planning_v_min_pu",.958);s.planning_vmax=num(o,"planning_v_max_pu",1.048);s.validation_vmin=num(o,"validation_v_min_pu",.95);s.validation_vmax=num(o,"validation_v_max_pu",1.05);}
    // Radial topology is immutable during one solve.  Precomputing traversal
    // order removes millions of equivalent depth scans/sorts from HYBRID seed
    // search without changing a single candidate, constraint or tie break.
    const int nb=(int)s.buses.size(),nl=(int)s.branches.size();std::vector<int>depth(nb,0);bool changed=true;for(int loop=0;loop<nb&&changed;++loop){changed=false;for(int l=0;l<nl;++l){int fi=s.bus_index.at(s.branches[l].from),ti=s.bus_index.at(s.branches[l].to);if(depth[ti]<=depth[fi]){depth[ti]=depth[fi]+1;changed=true;}}}s.topology_desc.resize(nb);std::iota(s.topology_desc.begin(),s.topology_desc.end(),0);std::sort(s.topology_desc.begin(),s.topology_desc.end(),[&](int a,int b){return depth[a]>depth[b];});s.topology_asc=s.topology_desc;std::reverse(s.topology_asc.begin(),s.topology_asc.end());s.zbase=s.vbase_kv*s.vbase_kv/(s.sbase_kva/1000.0);
    return s;
}

static double interp_h2(const Electrolyzer&e,double p){if(p<=EPS)return 0; if(e.p_bp.empty())return 0; if(p<=e.p_bp.front())return e.h_bp.front()*(p/e.p_bp.front());for(size_t k=1;k<e.p_bp.size();++k){if(p<=e.p_bp[k]+EPS){double a=(p-e.p_bp[k-1])/(e.p_bp[k]-e.p_bp[k-1]);return e.h_bp[k-1]+a*(e.h_bp[k]-e.h_bp[k-1]);}}return e.h_bp.back();}
static int active_segment(const Electrolyzer&e,double p){if(p<=EPS)return -1;for(size_t k=1;k<e.p_bp.size();++k)if(p<=e.p_bp[k]+EPS)return (int)k-1;return std::max(0,(int)e.p_bp.size()-2);}
static std::vector<double> power_levels(const Electrolyzer&e){std::vector<double>v{0.0};for(double p:e.p_bp)v.push_back(p);for(size_t k=1;k<e.p_bp.size();++k)v.push_back(0.5*(e.p_bp[k-1]+e.p_bp[k]));if(!e.p_bp.empty()&&e.initial_power>=e.p_bp.front()&&e.initial_power<=e.p_bp.back())v.push_back(e.initial_power);std::sort(v.begin(),v.end());v.erase(std::unique(v.begin(),v.end(),[](double a,double b){return std::abs(a-b)<1e-6;}),v.end());return v;}

struct NetworkEval { bool feasible{true}; double vmin{2},vmax{0},max_loading{},voltage_dev{},grid_net{},loss_est{}; std::optional<double> vmin_non_slack,vmax_non_slack;std::optional<int> vmin_bus,vmax_bus,vmin_non_slack_bus,vmax_non_slack_bus; std::vector<double> voltages,loading; std::vector<double> used_renew; };

static NetworkEval linear_network(const Scenario&s,int t,const std::vector<double>&ely_power,double compressor_kw,std::vector<double> used){
    NetworkEval out; out.used_renew=used; const int nb=s.buses.size(), nl=s.branches.size();
    auto compute=[&](){
        std::vector<double> p(nb,0),q(nb,0),P(nl,0),Q(nl,0),v2(nb,s.slack_v*s.slack_v); double avail_used=0;
        for(int i=0;i<nb;++i){p[i]=s.buses[i].p_load*s.load_mult[t];q[i]=s.buses[i].q_load*s.load_mult[t];}
        for(size_t e=0;e<s.elys.size();++e){auto it=s.bus_index.find(s.elys[e].bus);if(it!=s.bus_index.end())p[it->second]+=ely_power[e];}
        if(auto it=s.bus_index.find(s.h2.bus);it!=s.bus_index.end())p[it->second]+=compressor_kw;
        for(size_t r=0;r<s.renewables.size();++r){auto it=s.bus_index.find(s.renewables[r].bus);if(it!=s.bus_index.end())p[it->second]-=out.used_renew[r];avail_used+=out.used_renew[r];}
        const auto& order=s.topology_desc;
        std::vector<double> subP=p,subQ=q;
        for(int bi:order){int bus=s.buses[bi].id;if(bus==s.slack)continue;auto pit=s.parent_branch.find(bus);if(pit==s.parent_branch.end())continue;int l=pit->second;P[l]=subP[bi];Q[l]=subQ[bi];int parent=s.bus_index.at(s.branches[l].from);subP[parent]+=P[l];subQ[parent]+=Q[l];}
        double grid=subP[s.bus_index.at(s.slack)];out.grid_net=grid;
        const auto& ascending=s.topology_asc;const double zbase=s.zbase;
        out.voltages.assign(nb,s.slack_v); out.loading.assign(nl,0);out.vmin=2;out.vmax=0;out.vmin_non_slack.reset();out.vmax_non_slack.reset();out.vmin_bus.reset();out.vmax_bus.reset();out.vmin_non_slack_bus.reset();out.vmax_non_slack_bus.reset();out.max_loading=0;out.voltage_dev=0;out.loss_est=0;
        for(int bi:ascending){int bus=s.buses[bi].id;if(bus==s.slack){v2[bi]=s.slack_v*s.slack_v;continue;}int l=s.parent_branch.at(bus);int parent=s.bus_index.at(s.branches[l].from);double rpu=s.branches[l].r/zbase,xpu=s.branches[l].x/zbase;double ppu=P[l]/s.sbase_kva,qpu=Q[l]/s.sbase_kva;v2[bi]=v2[parent]-2.0*(rpu*ppu+xpu*qpu);out.voltages[bi]=std::sqrt(std::max(1e-6,v2[bi]));double smva=std::sqrt(P[l]*P[l]+Q[l]*Q[l])/1000.0;out.loading[l]=s.branches[l].smax_mva>0?smva/s.branches[l].smax_mva:0;out.max_loading=std::max(out.max_loading,out.loading[l]);out.loss_est+=(P[l]*P[l]+Q[l]*Q[l])/(s.vbase_kv*s.vbase_kv*1e6)*s.branches[l].r;}
        for(int i=0;i<nb;++i){double vv=out.voltages[i];int bus=s.buses[i].id;if(!out.vmin_bus||vv<out.vmin){out.vmin=vv;out.vmin_bus=bus;}if(!out.vmax_bus||vv>out.vmax){out.vmax=vv;out.vmax_bus=bus;}if(bus!=s.slack){if(!out.vmin_non_slack||vv<*out.vmin_non_slack){out.vmin_non_slack=vv;out.vmin_non_slack_bus=bus;}if(!out.vmax_non_slack||vv>*out.vmax_non_slack){out.vmax_non_slack=vv;out.vmax_non_slack_bus=bus;}}out.voltage_dev+=std::abs(vv-1.0)*s.dt;}
        out.feasible=grid<=s.grid.import_limit+1e-6 && grid>=-s.grid.export_limit-1e-6 && out.vmin>=s.planning_vmin-2e-4 && out.vmax<=s.planning_vmax+2e-4 && out.max_loading<=1.0005;
    };
    // Grid export constraint can be handled by curtailing renewable before topology checks.
    for(int loop=0;loop<12;++loop){compute();if(out.grid_net>=-s.grid.export_limit-1e-6)break;double need=(-s.grid.export_limit)-out.grid_net;double total=std::accumulate(out.used_renew.begin(),out.used_renew.end(),0.0);if(total<=EPS)break;for(double&u:out.used_renew)u=std::max(0.0,u-need*(u/total));}
    // If over-voltage, curtail at the renewable bus currently showing highest voltage.
    // Each correction reduces only one asset. A fixed ten-step budget could
    // reject curtail-able expanded networks before every site was even visited.
    // Scale the finite correction budget with the actual asset inventory; retain
    // all existing voltage/thermal/export limits and the final feasibility gate.
    const size_t curtailment_steps=std::max<size_t>(10,s.renewables.size()*40);
    for(size_t loop=0;loop<curtailment_steps;++loop){compute();if(out.vmax<=s.planning_vmax+2e-4&&out.max_loading<=1.0005)break;int best=-1;double bestv=-1;for(size_t r=0;r<s.renewables.size();++r){int bi=s.bus_index.at(s.renewables[r].bus);double v=out.voltages[bi];if(out.used_renew[r]>EPS&&(best<0||v>bestv+1e-10||(std::abs(v-bestv)<=1e-10&&out.used_renew[r]>out.used_renew[best]))){bestv=v;best=(int)r;}}if(best<0)break;out.used_renew[best]*=.90;}
    compute();return out;
}

#include "network_cache.hpp"

struct ACPeriod { bool converged{false},passed{false}; double vmin{},vmax{},maxload{},loss_kw{},grid_p_kw{},grid_q_kvar{},residual{}; std::optional<double> vmin_non_slack,vmax_non_slack;std::optional<int> vmin_bus,vmax_bus,vmin_non_slack_bus,vmax_non_slack_bus; std::vector<double> v,loading; };
static ACPeriod ac_bfs_period(const Scenario&s,int t,const std::vector<double>&ely_power,double compressor_kw,const std::vector<double>&used){
    const int nb=s.buses.size(),nl=s.branches.size();ACPeriod o;std::vector<std::complex<double>>V(nb,{s.slack_v,0}),S(nb,{0,0}),Ibr(nl,{0,0});
    for(int i=0;i<nb;++i)S[i]={s.buses[i].p_load*s.load_mult[t]/s.sbase_kva,s.buses[i].q_load*s.load_mult[t]/s.sbase_kva};
    for(size_t e=0;e<s.elys.size();++e)S[s.bus_index.at(s.elys[e].bus)]+=std::complex<double>(ely_power[e]/s.sbase_kva,0);
    S[s.bus_index.at(s.h2.bus)]+=std::complex<double>(compressor_kw/s.sbase_kva,0);
    for(size_t r=0;r<s.renewables.size();++r)S[s.bus_index.at(s.renewables[r].bus)]-=std::complex<double>(used[r]/s.sbase_kva,0);
    const auto&desc=s.topology_desc;const auto&asc=s.topology_asc;const double zbase=s.zbase;
    for(int it=0;it<80;++it){std::vector<std::complex<double>>Ibus(nb,{0,0}),Isum(nb,{0,0});for(int i=0;i<nb;++i){auto vv=std::abs(V[i])<1e-6?std::complex<double>(1,0):V[i];Ibus[i]=std::conj(S[i]/vv);Isum[i]=Ibus[i];}for(int bi:desc){int bus=s.buses[bi].id;if(bus==s.slack)continue;int l=s.parent_branch.at(bus);Ibr[l]=Isum[bi];int p=s.bus_index.at(s.branches[l].from);Isum[p]+=Ibr[l];}auto old=V;V[s.bus_index.at(s.slack)]={s.slack_v,0};for(int bi:asc){int bus=s.buses[bi].id;if(bus==s.slack)continue;int l=s.parent_branch.at(bus);int p=s.bus_index.at(s.branches[l].from);std::complex<double>z(s.branches[l].r/zbase,s.branches[l].x/zbase);V[bi]=V[p]-z*Ibr[l];}double res=0;for(int i=0;i<nb;++i)res=std::max(res,std::abs(V[i]-old[i]));o.residual=res;if(res<1e-10){o.converged=true;break;}}
    o.v.resize(nb);o.loading.resize(nl);o.vmin=2;o.vmax=0;o.maxload=0;o.loss_kw=0;bool pass=o.converged;
    for(int i=0;i<nb;++i){o.v[i]=std::abs(V[i]);int bus=s.buses[i].id;if(!o.vmin_bus||o.v[i]<o.vmin){o.vmin=o.v[i];o.vmin_bus=bus;}if(!o.vmax_bus||o.v[i]>o.vmax){o.vmax=o.v[i];o.vmax_bus=bus;}if(bus!=s.slack){if(!o.vmin_non_slack||o.v[i]<*o.vmin_non_slack){o.vmin_non_slack=o.v[i];o.vmin_non_slack_bus=bus;}if(!o.vmax_non_slack||o.v[i]>*o.vmax_non_slack){o.vmax_non_slack=o.v[i];o.vmax_non_slack_bus=bus;}}double lo=std::max(s.validation_vmin,s.buses[i].vmin),hi=std::min(s.validation_vmax,s.buses[i].vmax);if(o.v[i]<lo-1e-6||o.v[i]>hi+1e-6)pass=false;}
    for(int l=0;l<nl;++l){int a=s.bus_index.at(s.branches[l].from),b=s.bus_index.at(s.branches[l].to);double sfrom=std::abs(V[a]*std::conj(Ibr[l]))*(s.sbase_kva/1000.0),sto=std::abs(V[b]*std::conj(Ibr[l]))*(s.sbase_kva/1000.0);o.loading[l]=std::max(sfrom,sto)/s.branches[l].smax_mva;o.maxload=std::max(o.maxload,o.loading[l]);if(o.loading[l]>1.000001)pass=false;double rpu=s.branches[l].r/zbase;o.loss_kw+=std::norm(Ibr[l])*rpu*s.sbase_kva;}
    // The grid supplies both downstream branch currents and any net constant-PQ
    // injection located directly at the slack bus. The previous expression
    // omitted the latter and also threw for a valid single-bus network.
    const int slackIndex=s.bus_index.at(s.slack);auto slackVoltage=std::abs(V[slackIndex])<1e-9?std::complex<double>(s.slack_v,0):V[slackIndex];
    std::complex<double>islack=std::conj(S[slackIndex]/slackVoltage);auto childIt=s.children_branches.find(s.slack);if(childIt!=s.children_branches.end())for(int l:childIt->second)islack+=Ibr[l];auto sg=V[slackIndex]*std::conj(islack)*s.sbase_kva;o.grid_p_kw=sg.real();o.grid_q_kvar=sg.imag();if(o.grid_p_kw>s.grid.import_limit+1e-5||o.grid_p_kw<-s.grid.export_limit-1e-5||std::abs(o.grid_q_kvar)>s.grid.q_limit+1e-5)pass=false;o.passed=pass;return o;
}

struct H2Step {double prod{},direct{},charge{},discharge{},served{},shortage{},vent{},inventory{},compressor{};};
static H2Step h2_step(const Scenario&s,double prev,double production,int t){H2Step h;h.prod=production;double inv0=prev*s.h2.decay;double demand=s.h2.demand[t];h.direct=std::min(production,demand);double surplus=production-h.direct,deficit=demand-h.direct;if(surplus>EPS){double cap=(s.h2.smax-inv0)/(std::max(EPS,s.h2.eta_ch)*s.dt);h.charge=std::max(0.0,std::min({surplus,s.h2.chmax,cap}));h.vent=std::max(0.0,surplus-h.charge);h.inventory=inv0+h.charge*s.h2.eta_ch*s.dt;h.served=h.direct;}else{double possible=(inv0-s.h2.smin)*s.h2.eta_dis/s.dt;h.discharge=std::max(0.0,std::min({deficit,s.h2.dismax,possible}));h.inventory=inv0-h.discharge/std::max(EPS,s.h2.eta_dis)*s.dt;h.served=h.direct+h.discharge;h.shortage=std::max(0.0,demand-h.served);}h.compressor=s.h2.comp_ch*h.charge+s.h2.comp_dis*h.discharge;return h;}

// Leakage is part of the mass balance and may move a tank at its lower
// bound below that bound. Reject that trajectory instead of clamping away loss.
static bool h2_inventory_in_bounds(const Scenario&s,double inventory){
    return std::isfinite(inventory)&&inventory>=s.h2.smin-1e-6&&inventory<=s.h2.smax+1e-6;
}
struct PathNode { std::shared_ptr<PathNode> prev; int t{}; std::vector<double> p; H2Step h; NetworkEval net; double step_cost{},cum_cost{},cum_curt{},cum_vdev{}; };
struct State { double inventory{},cum_cost{},cum_curt{},cum_vdev{}; std::vector<double> prev_power; std::vector<int> age; std::shared_ptr<PathNode> node; size_t source_beam{};unsigned long long source_combo{}; };
struct SolveOpts {
    int beam_width{150};
    std::optional<double> epsilon_curt;
    std::optional<double> cost_budget;
    double curtail_weight{1.0};
    double voltage_weight{1.0};
    bool minimize_curtail{false};
    bool minimize_voltage{false};
    std::optional<double> soft_terminal_target;
    double terminal_weight{45.0};
};

static bool transition_ok(const Electrolyzer&e,double prev,double next,int age,double dt){bool po=prev>EPS,no=next>EPS;if(po&&no){if(next-prev>e.ru*dt+1e-6||prev-next>e.rd*dt+1e-6)return false;}else if(!po&&no){if(-age<e.min_down)return false;if(next>e.startup_ramp+1e-6)return false;}else if(po&&!no){if(age<e.min_up)return false;if(prev>e.shutdown_ramp+1e-6)return false;}return true;}
static int next_age(int age,bool prev_on,bool next_on){if(next_on)return prev_on?std::min(99,age+1):1;return !prev_on?std::max(-99,age-1):-1;}
// AC network feasibility does not establish actuator operating feasibility.
// Imported schedules must independently obey stable power and transition limits.
static bj::object minimum_power_constraints(const Scenario&s,size_t e,int t,double power,const char* stage){
    return bj::object{{"passed",false},{"stage",stage},{"constraint","electrolyzer_minimum_stable_power"},{"device",s.elys[e].id},{"first_invalid_period",t},{"label",s.labels[t]},{"power_kw",power},{"minimum_stable_power_kw",s.elys[e].p_bp.front()},{"maximum_power_kw",s.elys[e].p_bp.back()},{"off_power_allowed_kw",0.0}};
}
static bj::object transition_constraints(const Scenario&s,size_t e,int t,double previous,double power,int age,const char* stage){
    const auto& dev=s.elys[e];
    return bj::object{{"passed",false},{"stage",stage},{"constraint","electrolyzer_transition"},{"device",dev.id},{"first_invalid_period",t},{"label",s.labels[t]},{"previous_power_kw",previous},{"power_kw",power},{"previous_state_duration_periods",age},{"step_hours",s.dt},{"ramp_up_kw_per_h",dev.ru},{"ramp_down_kw_per_h",dev.rd},{"startup_ramp_limit_kw",dev.startup_ramp},{"shutdown_ramp_limit_kw",dev.shutdown_ramp},{"min_up_periods",dev.min_up},{"min_down_periods",dev.min_down}};
}

static double step_operating_cost(const Scenario&s,int t,const std::vector<double>&prev,const std::vector<double>&p,const H2Step&h,const NetworkEval&n){double c=0;double imp=std::max(0.0,n.grid_net),exp=std::max(0.0,-n.grid_net);c+=(imp*s.grid.buy[t]-exp*s.grid.sell[t])*s.dt;for(size_t r=0;r<s.renewables.size();++r)c+=n.used_renew[r]*s.renewables[r].om*s.dt;for(size_t e=0;e<s.elys.size();++e){const auto&x=s.elys[e];bool po=prev[e]>EPS,no=p[e]>EPS;c+=p[e]*x.om*s.dt+std::abs(p[e]-prev[e])*x.ramp_cost;if(!po&&no)c+=x.startup_cost;if(po&&!no)c+=x.shutdown_cost;}double avail=0,used=0;for(size_t r=0;r<s.renewables.size();++r){avail+=s.renewables[r].available[t];used+=n.used_renew[r];}double curt=std::max(0.0,avail-used);c+=curt*s.curtail_penalty*s.dt+h.shortage*s.h2.short_pen*s.dt+h.vent*s.h2.vent_pen*s.dt+c*0; c+=n.voltage_dev*s.voltage_penalty;return c;}

static std::string state_key(const State&st,const std::vector<std::vector<double>>&levels,const std::vector<Electrolyzer>&assets){std::string q;q.reserve(st.prev_power.size()*7+12);for(size_t e=0;e<st.prev_power.size();++e){auto it=std::lower_bound(levels[e].begin(),levels[e].end(),st.prev_power[e]-1e-6);q+=std::to_string(it-levels[e].begin());q+=',';q+=std::to_string(std::max(-assets[e].min_down,std::min(assets[e].min_up,st.age[e])));q+=';';}q+='H';q+=std::to_string((int)std::lround(st.inventory/2.0));return q;}

struct DispatchResult {bool feasible{false};double cost{},curt{},vdev{},solve_ms{};long long evaluated{};int beam_width{};std::vector<std::vector<double>>ely_power;std::vector<H2Step>h2;std::vector<NetworkEval>lin;std::string infeasible_reason;bj::object replay_constraints;};
static DispatchResult solve_dispatch(const Scenario&s,const SolveOpts&o,const char* progressStage="native_dispatch"){
    auto start=Clock::now();DispatchResult out;out.beam_width=o.beam_width;const size_t ne=s.elys.size();
    std::vector<std::vector<double>>levels;for(const auto&e:s.elys)levels.push_back(power_levels(e));
    State init;init.inventory=s.h2.sinit;init.prev_power.resize(ne);init.age.resize(ne);
    for(size_t e=0;e<ne;++e){init.prev_power[e]=s.elys[e].initial_power;init.age[e]=s.elys[e].initial_on?std::max(1,s.elys[e].initial_duration):-std::max(1,s.elys[e].initial_duration);}
    std::vector<State>beam{init};double max_prod_future=0;
    for(const auto&ee:s.elys)max_prod_future+=ee.h_bp.empty()?0.0:ee.h_bp.back();
    std::vector<double>max_gain_after(s.periods,0.0);
    for(int tt=0;tt<s.periods;++tt)for(int uu=tt+1;uu<s.periods;++uu){double surplus=std::max(0.0,max_prod_future-s.h2.demand[uu]);max_gain_after[tt]+=std::min(surplus,s.h2.chmax)*s.h2.eta_ch*s.dt;}
    auto origin_less=[](const State&a,const State&b){return a.source_beam!=b.source_beam?a.source_beam<b.source_beam:a.source_combo<b.source_combo;};
    auto merge_score=[&](const State&x){return x.cum_cost+(o.minimize_curtail?x.cum_curt*10000:0)+(o.minimize_voltage?x.cum_vdev*100000:0);};
    for(int t=0;t<s.periods;++t){
        check_compute_budget();
        struct BestShard{std::mutex mutex;std::unordered_map<std::string,State>states;};
        std::array<BestShard,32>best;NetworkMemo memo(s,t);
        std::vector<double>available(s.renewables.size());double avail=0;
        for(size_t r=0;r<available.size();++r){available[r]=s.renewables[r].available[t];avail+=available[r];}
        std::vector<long long>counts(beam.size(),0);std::atomic<size_t>completed{0};
        auto report=[&]{
            if(active_progress_id.empty())return;
            bj::object event{{"event","progress"},{"progress_id",active_progress_id},{"stage","native_seed_expand"},
                {"parent_stage",progressStage},
                {"period_index",t},{"periods",s.periods},{"completed_units",completed.load()},{"total_units",beam.size()},
                {"stage_label",std::string("种子搜索 ")+std::to_string(t+1)+"/"+std::to_string(s.periods)+" 候选状态 "+std::to_string(completed.load())+"/"+std::to_string(beam.size())}};
            if(active_rolling_index>=0){event["rolling_index"]=active_rolling_index;event["rolling_total"]=active_rolling_total;}
            std::cout<<bj::serialize(event)<<std::endl;
        };
        parallel_for(beam.size(),[&](size_t bi){
            const auto&st=beam[bi];std::vector<double>combo(ne,0);unsigned long long ordinal=0;
            std::function<void(size_t)>rec=[&](size_t eidx){
                if(eidx<ne){for(double p:levels[eidx])if(transition_ok(s.elys[eidx],st.prev_power[eidx],p,st.age[eidx],s.dt)){combo[eidx]=p;rec(eidx+1);}return;}
                ++counts[bi];auto candidate_order=ordinal++;if((candidate_order&127)==0)check_compute_budget();
                double prod=0;for(size_t e=0;e<ne;++e)prod+=interp_h2(s.elys[e],combo[e]);
                H2Step hs=h2_step(s,st.inventory,prod,t);if(!h2_inventory_in_bounds(s,hs.inventory))return;
                if(t==s.h2.midnight_index&&hs.inventory<s.h2.midnight_min-1e-6)return;
                auto cached=memo.get(combo,hs.compressor,available);const auto&net=*cached;if(!net.feasible)return;
                double use=0;for(double p:net.used_renew)use+=p;
                double curt=(avail-use)*s.dt,newcurt=st.cum_curt+curt;
                if(o.epsilon_curt&&newcurt>*o.epsilon_curt+1e-6)return;
                double stepc=step_operating_cost(s,t,st.prev_power,combo,hs,net);
                State ns;ns.inventory=hs.inventory;ns.prev_power=combo;ns.age.resize(ne);
                ns.source_beam=bi;ns.source_combo=candidate_order;
                for(size_t e=0;e<ne;++e)ns.age[e]=next_age(st.age[e],st.prev_power[e]>EPS,combo[e]>EPS);
                ns.cum_cost=st.cum_cost+stepc;ns.cum_curt=newcurt;ns.cum_vdev=st.cum_vdev+net.voltage_dev;
                if(ns.inventory+max_gain_after[t]<s.h2.sterm-1e-6)return;
                if(t==s.periods-1&&ns.inventory<s.h2.sterm-1e-6)return;
                std::string key=state_key(ns,levels,s.elys);auto&shard=best[std::hash<std::string>{}(key)%best.size()];
                std::lock_guard<std::mutex>lock(shard.mutex);auto it=shard.states.find(key);
                double score=merge_score(ns);
                if(it!=shard.states.end()){double previous=merge_score(it->second);if(score>previous||(score==previous&&!origin_less(ns,it->second)))return;}
                auto node=std::make_shared<PathNode>();node->prev=st.node;node->t=t;node->p=combo;node->h=hs;node->net=net;node->step_cost=stepc;
                node->cum_cost=ns.cum_cost;node->cum_curt=ns.cum_curt;node->cum_vdev=ns.cum_vdev;ns.node=std::move(node);
                if(it==shard.states.end())shard.states.emplace(std::move(key),std::move(ns));else it->second=std::move(ns);
            };
            rec(0);completed.fetch_add(1);
        },report);
        for(auto n:counts)out.evaluated+=n;
        std::vector<State>next;for(auto&shard:best)for(auto&kv:shard.states)next.push_back(std::move(kv.second));
        auto rank_state=[&](const State&x){
            double terminal_target=o.soft_terminal_target.value_or(s.h2.sterm),terminal_pen=std::max(0.0,terminal_target-x.inventory)*o.terminal_weight;
            double score=x.cum_cost;
            if(o.minimize_curtail)score=x.cum_curt*10000+x.cum_cost*1e-3;
            else if(o.minimize_voltage)score=x.cum_vdev*100000+x.cum_cost*1e-3;
            else score+=o.curtail_weight*x.cum_curt*s.curtail_penalty+o.voltage_weight*x.cum_vdev*s.voltage_penalty;
            return score+terminal_pen;
        };
        std::sort(next.begin(),next.end(),[&](const State&a,const State&b){double x=rank_state(a),y=rank_state(b);return x!=y?x<y:origin_less(a,b);});
        if((int)next.size()>o.beam_width)next.resize(o.beam_width);
        beam.swap(next);emit_progress(progressStage,t+1,s.periods,std::string("确定性种子搜索 ")+std::to_string(t+1)+"/"+std::to_string(s.periods));if(beam.empty())break;
    }
    if(!beam.empty()){
        auto feasible=beam;
        if(o.cost_budget)feasible.erase(std::remove_if(feasible.begin(),feasible.end(),[&](const State&x){return x.cum_cost>*o.cost_budget+1e-6;}),feasible.end());
        if(!feasible.empty()){
            std::sort(feasible.begin(),feasible.end(),[&](const State&a,const State&b){
                if(o.minimize_curtail&&std::abs(a.cum_curt-b.cum_curt)>1e-6)return a.cum_curt<b.cum_curt;
                if(o.minimize_voltage&&std::abs(a.cum_vdev-b.cum_vdev)>1e-9)return a.cum_vdev<b.cum_vdev;
                return a.cum_cost!=b.cum_cost?a.cum_cost<b.cum_cost:origin_less(a,b);
            });
            const State&chosen=feasible.front();out.feasible=true;out.cost=chosen.cum_cost;out.curt=chosen.cum_curt;out.vdev=chosen.cum_vdev;
            out.ely_power.assign(ne,std::vector<double>(s.periods));out.h2.resize(s.periods);out.lin.resize(s.periods);
            for(auto n=chosen.node;n;n=n->prev){for(size_t e=0;e<ne;++e)out.ely_power[e][n->t]=n->p[e];out.h2[n->t]=n->h;out.lin[n->t]=n->net;}
        }
    }
    out.solve_ms=std::chrono::duration<double,std::milli>(Clock::now()-start).count();return out;
}



// -------------------- True NSGA-II multi-objective optimizer --------------------
// Chromosome: one discrete operating-level index for each electrolyzer and hour.
// Objectives: operating cost, renewable curtailment, voltage-deviation integral.
// Constraints: min up/down, ramping, terminal H2 inventory and linearized network limits.
// Independent AC BFS is still executed on returned candidates by result_json().
struct GAIndividual {
    std::vector<int> gene;
    DispatchResult dispatch;
    double violation{INF};
    int rank{std::numeric_limits<int>::max()};
    double crowd{0.0};
};

static DispatchResult evaluate_gene(const Scenario& s, const std::vector<int>& gene,
                                    const std::vector<std::vector<double>>& levels,
                                    double& violation, std::vector<std::unique_ptr<NetworkMemo>>* memo=nullptr) {
    DispatchResult out; violation=0.0; const size_t ne=s.elys.size();
    out.ely_power.assign(ne,std::vector<double>(s.periods,0.0));
    out.h2.resize(s.periods); out.lin.resize(s.periods);
    std::vector<double> prev(ne,0.0); std::vector<int> age(ne,0);
    for(size_t e=0;e<ne;++e){prev[e]=s.elys[e].initial_power;age[e]=s.elys[e].initial_on?std::max(1,s.elys[e].initial_duration):-std::max(1,s.elys[e].initial_duration);}
    double inventory=s.h2.sinit,cost=0,curt=0,vdev=0; long long evaluated=0;
    for(int t=0;t<s.periods;++t){
        check_compute_budget();
        std::vector<double> p(ne,0.0);
        for(size_t e=0;e<ne;++e){
            int desired=gene.empty()?0:gene[t*(int)ne+(int)e]; desired=std::max(0,std::min(desired,(int)levels[e].size()-1));
            int best=-1; double bestDist=INF;
            for(int j=0;j<(int)levels[e].size();++j){
                double candidate=levels[e][j]; if(!transition_ok(s.elys[e],prev[e],candidate,age[e],s.dt))continue;
                double dist=std::abs(candidate-levels[e][desired]); if(dist<bestDist){bestDist=dist;best=j;}
            }
            if(best<0){ violation+=1000.0; best=0; }
            p[e]=levels[e][best]; out.ely_power[e][t]=p[e];
        }
        double prod=0;for(size_t e=0;e<ne;++e)prod+=interp_h2(s.elys[e],p[e]);
        H2Step h=h2_step(s,inventory,prod,t); out.h2[t]=h; inventory=h.inventory;
        if(!h2_inventory_in_bounds(s,inventory))violation+=1000.0;
        if(t==s.h2.midnight_index&&inventory<s.h2.midnight_min-1e-6)
            violation+=(s.h2.midnight_min-inventory)*10.0;
        std::vector<double> used(s.renewables.size());for(size_t r=0;r<used.size();++r)used[r]=s.renewables[r].available[t];
        NetworkEval net=memo?*(*memo)[t]->get(p,h.compressor,used):linear_network(s,t,p,h.compressor,used);out.lin[t]=net;evaluated++;
        if(!net.feasible)violation+=100.0;
        double avail=0,use=0;for(size_t r=0;r<used.size();++r){avail+=s.renewables[r].available[t];use+=net.used_renew[r];}
        curt+=std::max(0.0,avail-use)*s.dt; vdev+=net.voltage_dev;
        cost+=step_operating_cost(s,t,prev,p,h,net);
        for(size_t e=0;e<ne;++e){age[e]=next_age(age[e],prev[e]>EPS,p[e]>EPS);prev[e]=p[e];}
    }
    if(inventory<s.h2.sterm-1e-6) violation += (s.h2.sterm-inventory)*10.0;
    out.feasible=violation<=1e-8;out.cost=cost;out.curt=curt;out.vdev=vdev;out.evaluated=evaluated;out.beam_width=0;
    return out;
}

static bool ga_feasible(const GAIndividual& a){return a.violation<=1e-8&&a.dispatch.feasible;}

// Native search integrates absolute voltage-magnitude deviation, not deviation
// of voltage squared.  Keep the historical numeric field as a compatibility
// alias, and publish the actual formula/unit so the UI cannot mistake it for
// the separate Python MILP |V^2-1| objective.  No search value is changed.
static bj::object native_objective_definitions(){
    return bj::object{
        {"schema_version","native-objectives-v1"},
        {"dispatch_cost_yuan",bj::object{{"unit","yuan"},{"definition","planned grid purchase minus sale, renewable/electrolyzer operating and transition costs, curtailment, hydrogen shortage/vent and configured voltage-deviation penalty"},{"basis","linearized_network_search"}}},
        {"curtailment_kwh",bj::object{{"unit","kWh"},{"definition","sum_t (available_renewable_kw[t]-used_renewable_kw[t])*step_hours"},{"basis","linearized_network_search"}}},
        {"voltage_deviation_pu_h",bj::object{{"unit","p.u.·h"},{"definition","sum_b,t abs(V_linear_pu[b,t]-1.0)*step_hours"},{"basis","linearized_network_search"},{"includes_slack_bus",true},{"legacy_field","voltage_deviation_pu2h"},{"legacy_field_is_unit_compatibility_alias",true}}}
    };
}
static bj::object native_pareto_selection_rule(){
    return bj::object{
        {"method","minimum_equal_weight_minmax_normalized_distance_to_ideal"},
        {"objective_fields",bj::array{"dispatch_cost_yuan","curtailment_kwh","voltage_deviation_pu_h"}},
        {"weights",bj::array{1.0,1.0,1.0}},
        {"normalization_pool","returned candidates after cost-sorted front sampling"},
        {"normalization","(f-min(f))/max(epsilon,max(f)-min(f)); epsilon=[1e-9,1e-9,1e-12]"},
        {"distance","sqrt(normalized_cost^2+normalized_curtailment^2+normalized_voltage_deviation^2)"},
        {"constant_objective_contribution",0.0},
        {"tie_break","first returned candidate; candidates sorted by cost, then curtailment, then voltage deviation"},
        {"ac_validation_scope","selected schedule only; unselected candidates require replay before execution"},
        {"global_optimum_certificate",false}
    };
}
static bool ga_dominates(const GAIndividual& a,const GAIndividual& b){
    const bool af=ga_feasible(a),bf=ga_feasible(b); if(af!=bf)return af;
    if(!af&&!bf)return a.violation+1e-9<b.violation;
    bool le=a.dispatch.cost<=b.dispatch.cost+1e-9&&a.dispatch.curt<=b.dispatch.curt+1e-9&&a.dispatch.vdev<=b.dispatch.vdev+1e-12;
    bool lt=a.dispatch.cost<b.dispatch.cost-1e-9||a.dispatch.curt<b.dispatch.curt-1e-9||a.dispatch.vdev<b.dispatch.vdev-1e-12;return le&&lt;
}
static std::vector<std::vector<int>> ga_sort_fronts(std::vector<GAIndividual>& pop){
    const int n=(int)pop.size();std::vector<std::vector<int>> dominated(n);std::vector<int>count(n,0),first;
    for(int i=0;i<n;++i){pop[i].rank=std::numeric_limits<int>::max();pop[i].crowd=0;for(int j=0;j<n;++j){if(i==j)continue;if(ga_dominates(pop[i],pop[j]))dominated[i].push_back(j);else if(ga_dominates(pop[j],pop[i]))count[i]++;}if(count[i]==0){pop[i].rank=0;first.push_back(i);}}
    std::vector<std::vector<int>> fronts;if(!first.empty())fronts.push_back(first);int r=0;while(r<(int)fronts.size()){std::vector<int>next;for(int i:fronts[r])for(int j:dominated[i])if(--count[j]==0){pop[j].rank=r+1;next.push_back(j);}if(!next.empty())fronts.push_back(next);r++;}
    return fronts;
}
static void ga_crowding(std::vector<GAIndividual>&pop,const std::vector<int>&front){
    if(front.empty())return;for(int i:front)pop[i].crowd=0;if(front.size()<=2){for(int i:front)pop[i].crowd=INF;return;}
    auto one=[&](auto getter){std::vector<int>ord=front;std::sort(ord.begin(),ord.end(),[&](int a,int b){return getter(pop[a])<getter(pop[b]);});double lo=getter(pop[ord.front()]),hi=getter(pop[ord.back()]);pop[ord.front()].crowd=pop[ord.back()].crowd=INF;if(hi-lo<1e-12)return;for(size_t k=1;k+1<ord.size();++k)pop[ord[k]].crowd+=(getter(pop[ord[k+1]])-getter(pop[ord[k-1]]))/(hi-lo);};
    one([](const GAIndividual&x){return x.dispatch.cost;});one([](const GAIndividual&x){return x.dispatch.curt;});one([](const GAIndividual&x){return x.dispatch.vdev;});
}
struct NSGAResult{std::vector<GAIndividual>front;GAIndividual selected;double solve_ms{};long long evaluations{};int population{},generations{},seed_beam_width{};unsigned seed{};};
static NSGAResult solve_nsga2(const Scenario&s,int population,int generations,unsigned seed,double crossoverRate,double mutationRate,std::optional<double> softTerminalTarget=std::nullopt,double terminalWeight=0.0){
    auto started=Clock::now();population=std::max(24,std::min(population,240));generations=std::max(10,std::min(generations,400));
    std::vector<std::vector<double>>levels;for(const auto&e:s.elys)levels.push_back(power_levels(e));const int ne=(int)s.elys.size(),L=s.periods*ne;
    std::mt19937 rng(seed);std::uniform_real_distribution<double>u01(0,1);long long evals=0;
    std::vector<std::unique_ptr<NetworkMemo>>memo;
    for(int t=0;t<s.periods;++t)memo.push_back(std::make_unique<NetworkMemo>(s,t,16*1024*1024/std::max(1,s.periods)));
    auto chromosome=[](std::vector<int>g){GAIndividual x;x.gene=std::move(g);return x;};
    auto evaluate_population=[&](std::vector<GAIndividual>&group){
        parallel_for(group.size(),[&](size_t i){auto&x=group[i];x.dispatch=evaluate_gene(s,x.gene,levels,x.violation,&memo);
            if(softTerminalTarget&&x.dispatch.feasible&&!x.dispatch.h2.empty()){double shortfall=std::max(0.0,*softTerminalTarget-x.dispatch.h2.back().inventory);x.dispatch.cost+=shortfall*terminalWeight;}
        });
        for(const auto&x:group)evals+=x.dispatch.evaluated;
    };
    std::vector<GAIndividual>pop;pop.reserve(population);
    // Seed one high-quality feasible chromosome from the deterministic search, then diversify.
    SolveOpts seedOpts;seedOpts.beam_width=std::max(120,population*2);auto seedDispatch=solve_dispatch(s,seedOpts,"native_seed");
    if(seedDispatch.feasible){std::vector<int>g(L,0);for(int t=0;t<s.periods;++t)for(int e=0;e<ne;++e){double p=seedDispatch.ely_power[e][t];int best=0;double dist=INF;for(int j=0;j<(int)levels[e].size();++j){double d=std::abs(levels[e][j]-p);if(d<dist){dist=d;best=j;}}g[t*ne+e]=best;}pop.push_back(chromosome(g));}
    while((int)pop.size()<population){std::vector<int>g(L,0);for(int i=0;i<L;++i){int e=i%ne;std::uniform_int_distribution<int>pick(0,(int)levels[e].size()-1);g[i]=pick(rng);}pop.push_back(chromosome(std::move(g)));}
    evaluate_population(pop);
    auto tournament=[&](const std::vector<GAIndividual>&p)->int{std::uniform_int_distribution<int>pick(0,(int)p.size()-1);int a=pick(rng),b=pick(rng);if(p[a].rank!=p[b].rank)return p[a].rank<p[b].rank?a:b;if(p[a].crowd!=p[b].crowd)return p[a].crowd>p[b].crowd?a:b;return u01(rng)<.5?a:b;};
    for(int gen=0;gen<generations;++gen){auto fronts=ga_sort_fronts(pop);for(auto&f:fronts)ga_crowding(pop,f);std::vector<GAIndividual>kids;kids.reserve(population);
        while((int)kids.size()<population){int ia=tournament(pop),ib=tournament(pop);std::vector<int>a=pop[ia].gene,b=pop[ib].gene;
            if(L>2&&u01(rng)<crossoverRate){std::uniform_int_distribution<int>cut(0,L-1);int c1=cut(rng),c2=cut(rng);if(c1>c2)std::swap(c1,c2);for(int i=c1;i<=c2;++i)std::swap(a[i],b[i]);}
            auto mutate=[&](std::vector<int>&g){for(int i=0;i<L;++i)if(u01(rng)<mutationRate){int e=i%ne;if(u01(rng)<.72){int step=u01(rng)<.5?-1:1;g[i]=std::max(0,std::min(g[i]+step,(int)levels[e].size()-1));}else{std::uniform_int_distribution<int>pick(0,(int)levels[e].size()-1);g[i]=pick(rng);}}};mutate(a);mutate(b);kids.push_back(chromosome(std::move(a)));if((int)kids.size()<population)kids.push_back(chromosome(std::move(b)));}
        evaluate_population(kids);
        std::vector<GAIndividual>combined=pop;combined.insert(combined.end(),std::make_move_iterator(kids.begin()),std::make_move_iterator(kids.end()));auto fs=ga_sort_fronts(combined);std::vector<GAIndividual>next;next.reserve(population);for(auto&f:fs){ga_crowding(combined,f);if((int)next.size()+(int)f.size()<=population){for(int i:f)next.push_back(std::move(combined[i]));}else{std::sort(f.begin(),f.end(),[&](int a,int b){return combined[a].crowd>combined[b].crowd;});for(int i:f){if((int)next.size()>=population)break;next.push_back(std::move(combined[i]));}break;}}pop.swap(next);emit_progress("native_nsga_generation",gen+1,generations,std::string("NSGA-II 代际演化 ")+std::to_string(gen+1)+"/"+std::to_string(generations));
    }
    auto fronts=ga_sort_fronts(pop);for(auto&f:fronts)ga_crowding(pop,f);NSGAResult out;out.population=population;out.generations=generations;out.seed=seed;out.seed_beam_width=seedOpts.beam_width;out.evaluations=evals;out.solve_ms=std::chrono::duration<double,std::milli>(Clock::now()-started).count();
    if(fronts.empty())return out;for(int i:fronts[0])if(ga_feasible(pop[i]))out.front.push_back(pop[i]);if(out.front.empty()){for(auto&x:pop)if(ga_feasible(x))out.front.push_back(x);}if(out.front.empty())return out;
    // Remove objective duplicates and choose normalized knee/compromise point.
    std::sort(out.front.begin(),out.front.end(),[](const GAIndividual&a,const GAIndividual&b){if(std::abs(a.dispatch.cost-b.dispatch.cost)>1e-6)return a.dispatch.cost<b.dispatch.cost;if(std::abs(a.dispatch.curt-b.dispatch.curt)>1e-6)return a.dispatch.curt<b.dispatch.curt;return a.dispatch.vdev<b.dispatch.vdev;});
    out.front.erase(std::unique(out.front.begin(),out.front.end(),[](const GAIndividual&a,const GAIndividual&b){return std::abs(a.dispatch.cost-b.dispatch.cost)<1e-4&&std::abs(a.dispatch.curt-b.dispatch.curt)<1e-4&&std::abs(a.dispatch.vdev-b.dispatch.vdev)<1e-8;}),out.front.end());
    double cmin=INF,cmax=-INF,emin=INF,emax=-INF,vmin=INF,vmax=-INF;for(auto&x:out.front){cmin=std::min(cmin,x.dispatch.cost);cmax=std::max(cmax,x.dispatch.cost);emin=std::min(emin,x.dispatch.curt);emax=std::max(emax,x.dispatch.curt);vmin=std::min(vmin,x.dispatch.vdev);vmax=std::max(vmax,x.dispatch.vdev);}double best=INF;size_t bi=0;for(size_t i=0;i<out.front.size();++i){auto&d=out.front[i].dispatch;double c=(d.cost-cmin)/std::max(1e-9,cmax-cmin),e=(d.curt-emin)/std::max(1e-9,emax-emin),v=(d.vdev-vmin)/std::max(1e-12,vmax-vmin);double score=std::sqrt(c*c+e*e+v*v);if(score<best){best=score;bi=i;}}out.selected=out.front[bi];return out;
}

static bj::object result_json(const Scenario&s,const DispatchResult&d,bool full,const std::vector<bj::object>&pareto={},int selected=0){if(!d.feasible) return bj::object{{"status","INFEASIBLE"},{"engine",ENGINE_VERSION}};const int T=s.periods,nb=s.buses.size(),nl=s.branches.size();std::vector<double>load(T),ravail(T),rused(T),rcurt(T),gridin(T),gridout(T),epow(T),vmin(T),vmax(T),acgrid(T),loss(T),hprod(T),hdemand=s.h2.demand,hdirect(T),hserved(T),hshort(T),hinv(T),hch(T),hdis(T),hvent(T);std::vector<std::optional<double>>vminNonSlack(T),vmaxNonSlack(T);std::vector<std::optional<int>>vminBus(T),vmaxBus(T),vminNonSlackBus(T),vmaxNonSlackBus(T);std::vector<std::vector<double>>vmap(nb,std::vector<double>(T)),lmap(nl,std::vector<double>(T));std::vector<ACPeriod>ac(T);bool acpass=true;double acvmin=2,acvmax=0,maxload=0,totloss=0,rene_av_e=0,rene_use_e=0,grid_imp_e=0,grid_exp_e=0,h2prod=0,h2direct=0,h2served=0,h2short=0,ely_e=0,max_ac_residual=0,max_h2_inventory_residual=0,max_h2_production_split_residual=0,max_h2_demand_balance_residual=0;std::optional<double>acvminNonSlack,acvmaxNonSlack;std::optional<int>acvminNonSlackBus,acvmaxNonSlackBus;for(int t=0;t<T;++t){for(const auto&b:s.buses)load[t]+=b.p_load*s.load_mult[t];for(const auto&r:s.renewables)ravail[t]+=r.available[t];for(double u:d.lin[t].used_renew)rused[t]+=u;rcurt[t]=ravail[t]-rused[t];for(size_t e=0;e<s.elys.size();++e)epow[t]+=d.ely_power[e][t];gridin[t]=std::max(0.0,d.lin[t].grid_net);gridout[t]=std::max(0.0,-d.lin[t].grid_net);hprod[t]=d.h2[t].prod;hdirect[t]=d.h2[t].direct;hserved[t]=d.h2[t].served;hshort[t]=d.h2[t].shortage;hinv[t]=d.h2[t].inventory;hch[t]=d.h2[t].charge;hdis[t]=d.h2[t].discharge;hvent[t]=d.h2[t].vent;ac[t]=ac_bfs_period(s,t,[&](){std::vector<double>p;for(size_t e=0;e<s.elys.size();++e)p.push_back(d.ely_power[e][t]);return p;}(),d.h2[t].compressor,d.lin[t].used_renew);acpass=acpass&&ac[t].passed;vmin[t]=ac[t].vmin;vmax[t]=ac[t].vmax;vminNonSlack[t]=ac[t].vmin_non_slack;vmaxNonSlack[t]=ac[t].vmax_non_slack;vminBus[t]=ac[t].vmin_bus;vmaxBus[t]=ac[t].vmax_bus;vminNonSlackBus[t]=ac[t].vmin_non_slack_bus;vmaxNonSlackBus[t]=ac[t].vmax_non_slack_bus;if(ac[t].vmin_non_slack&&(!acvminNonSlack||*ac[t].vmin_non_slack<*acvminNonSlack)){acvminNonSlack=ac[t].vmin_non_slack;acvminNonSlackBus=ac[t].vmin_non_slack_bus;}if(ac[t].vmax_non_slack&&(!acvmaxNonSlack||*ac[t].vmax_non_slack>*acvmaxNonSlack)){acvmaxNonSlack=ac[t].vmax_non_slack;acvmaxNonSlackBus=ac[t].vmax_non_slack_bus;}acgrid[t]=ac[t].grid_p_kw;loss[t]=ac[t].loss_kw;acvmin=std::min(acvmin,vmin[t]);acvmax=std::max(acvmax,vmax[t]);maxload=std::max(maxload,ac[t].maxload);max_ac_residual=std::max(max_ac_residual,ac[t].residual);totloss+=loss[t]*s.dt;double prevInv=t?hinv[t-1]:s.h2.sinit;double decay=std::pow(std::max(0.0,1.0-s.h2.loss),s.dt);double expectedInv=prevInv*decay+hch[t]*s.h2.eta_ch*s.dt-hdis[t]/std::max(EPS,s.h2.eta_dis)*s.dt;max_h2_inventory_residual=std::max(max_h2_inventory_residual,std::abs(hinv[t]-expectedInv));max_h2_production_split_residual=std::max(max_h2_production_split_residual,std::abs(hprod[t]-hdirect[t]-hch[t]-hvent[t]));max_h2_demand_balance_residual=std::max(max_h2_demand_balance_residual,std::abs(hdemand[t]-hdirect[t]-hdis[t]-hshort[t]));for(int b=0;b<nb;++b)vmap[b][t]=ac[t].v[b];for(int l=0;l<nl;++l)lmap[l][t]=ac[t].loading[l];rene_av_e+=ravail[t]*s.dt;rene_use_e+=rused[t]*s.dt;grid_imp_e+=gridin[t]*s.dt;grid_exp_e+=gridout[t]*s.dt;h2prod+=hprod[t]*s.dt;h2direct+=hdirect[t]*s.dt;h2served+=hserved[t]*s.dt;h2short+=hshort[t]*s.dt;ely_e+=epow[t]*s.dt;}
    std::vector<double> acgridq(T);for(int t=0;t<T;++t)acgridq[t]=ac[t].grid_q_kvar;
    emit_progress("native_ac_validation",T,T,"非线性 AC 潮流复核完成");bj::object renew;for(size_t r=0;r<s.renewables.size();++r){std::vector<double>used(T),cur(T);for(int t=0;t<T;++t){used[t]=d.lin[t].used_renew[r];cur[t]=s.renewables[r].available[t]-used[t];}renew[s.renewables[r].id]=bj::object{{"kind",s.renewables[r].kind},{"bus",s.renewables[r].bus},{"available_kw",to_json(s.renewables[r].available)},{"used_kw",to_json(used)},{"curtailed_kw",to_json(cur)}};}
    bj::object elys;for(size_t e=0;e<s.elys.size();++e){std::vector<double>h(T),ramp(T);std::vector<int>on(T),st(T),sp(T),seg(T);for(int t=0;t<T;++t){h[t]=interp_h2(s.elys[e],d.ely_power[e][t]);on[t]=d.ely_power[e][t]>EPS;double prev=t?d.ely_power[e][t-1]:s.elys[e].initial_power;ramp[t]=d.ely_power[e][t]-prev;bool pon=prev>EPS;st[t]=(!pon&&on[t]);sp[t]=(pon&&!on[t]);seg[t]=active_segment(s.elys[e],d.ely_power[e][t]);}double avg=std::accumulate(d.ely_power[e].begin(),d.ely_power[e].end(),0.0)/T,sd=0,maxr=0;for(double p:d.ely_power[e])sd+=(p-avg)*(p-avg);sd=std::sqrt(sd/T);for(double x:ramp)maxr=std::max(maxr,std::abs(x));elys[s.elys[e].id]=bj::object{{"kind",s.elys[e].kind},{"bus",s.elys[e].bus},{"rated_power_kw",s.elys[e].p_bp.back()},{"power_kw",to_json(d.ely_power[e])},{"h2_kgph",to_json(h)},{"on",to_json(on)},{"start",to_json(st)},{"stop",to_json(sp)},{"ramp_delta_kw",to_json(ramp)},{"active_segment",to_json(seg)},{"analysis",bj::object{{"starts",std::accumulate(st.begin(),st.end(),0)},{"stops",std::accumulate(sp.begin(),sp.end(),0)},{"max_ramp_kw",maxr},{"mean_power_kw",avg},{"std_power_kw",sd},{"load_factor_pct",s.elys[e].p_bp.back()>0?avg/s.elys[e].p_bp.back()*100:0}}}};}
    bj::object volts,loads;for(int b=0;b<nb;++b)volts[std::to_string(s.buses[b].id)]=to_json(vmap[b]);for(int l=0;l<nl;++l)loads[s.branches[l].id]=to_json(lmap[l]);bj::array periods;for(int t=0;t<T;++t)periods.push_back(bj::object{{"loss_kw",loss[t]},{"min_voltage_pu",vmin[t]},{"max_voltage_pu",vmax[t]},{"min_voltage_bus",nullable(vminBus[t])},{"max_voltage_bus",nullable(vmaxBus[t])},{"min_non_slack_voltage_pu",nullable(vminNonSlack[t])},{"max_non_slack_voltage_pu",nullable(vmaxNonSlack[t])},{"min_non_slack_voltage_bus",nullable(vminNonSlackBus[t])},{"max_non_slack_voltage_bus",nullable(vmaxNonSlackBus[t])},{"max_line_loading_ratio",ac[t].maxload},{"passed",ac[t].passed}});
    bj::object ppack;if(full&&!pareto.empty()){bj::array pa;for(const auto&p:pareto)pa.push_back(p);ppack["algorithm"]=bj::object{{"name","NSGA-II multi-objective genetic algorithm"},{"engine",ENGINE_VERSION},{"mathematical_certificate",false},{"stochastic_metaheuristic",true}};ppack["search_audit"]=bj::object{{"native_subproblem_solves",(int)pareto.size()},{"real_milp_solves",0},{"total_seconds",0.0}};ppack["pareto"]=std::move(pa);ppack["selected"]=pareto[std::max(0,std::min(selected,(int)pareto.size()-1))];}
    bj::value util=rene_av_e>EPS?bj::value(rene_use_e/rene_av_e*100.0):bj::value(nullptr);double total_load_e=std::accumulate(load.begin(),load.end(),0.0)*s.dt;double local_renew_e=std::max(0.0,rene_use_e-grid_exp_e);bj::value local_abs_pct=rene_av_e>EPS?bj::value(100.0*local_renew_e/rene_av_e):bj::value(nullptr);double native_surplus_hours=0;for(int t=0;t<T;++t)if(ravail[t]>load[t]+1e-6)native_surplus_hours+=s.dt;bj::object metrics{{"objective_yuan",d.cost},{"dispatch_cost_yuan",d.cost},{"total_load_kwh",total_load_e},{"renewable_available_kwh",rene_av_e},{"renewable_used_kwh",rene_use_e},{"renewable_utilization_pct",util},{"renewable_local_absorption_kwh",local_renew_e},{"renewable_local_absorption_pct",local_abs_pct},{"renewable_to_native_load_ratio_pct",total_load_e>EPS?100.0*rene_av_e/total_load_e:0.0},{"native_renewable_surplus_hours",native_surplus_hours},{"curtailment_kwh",d.curt},{"grid_import_kwh",grid_imp_e},{"grid_export_kwh",grid_exp_e},{"hydrogen_production_kg",h2prod},{"hydrogen_served_kg",h2served},{"hydrogen_shortage_kg",h2short},{"system_specific_energy_kwh_per_kg_produced",h2prod>EPS?ely_e/h2prod:0},{"ac_voltage_min_pu",acvmin},{"ac_voltage_max_pu",acvmax},{"ac_voltage_min_non_slack_pu",nullable(acvminNonSlack)},{"ac_voltage_max_non_slack_pu",nullable(acvmaxNonSlack)},{"ac_slack_voltage_pu",s.slack_v},{"ac_slack_bus",s.slack},{"ac_voltage_qualification_pct",acpass?100.0:0.0},{"ac_max_line_loading_pct",maxload*100},{"ac_total_loss_kwh",totloss},{"multiobjective",bj::object{{"curtailment_kwh",d.curt},{"voltage_deviation_pu2h",d.vdev}}}};
    bj::object out{{"status",acpass?"AC_FEASIBLE_NATIVE":"VALIDATION_FAILED"},{"model_version",ENGINE_VERSION},{"result_data_contract_version","3.2-native-cpp-v1"},{"labels",[&](){bj::array a;for(auto&x:s.labels)a.push_back(bj::value(x));return a;}()},{"metrics",metrics},{"series",bj::object{{"load_kw",to_json(load)},{"renewable_available_kw",to_json(ravail)},{"renewable_used_kw",to_json(rused)},{"renewable_curtailed_kw",to_json(rcurt)},{"grid_import_kw",to_json(gridin)},{"grid_export_kw",to_json(gridout)},{"electrolyzer_power_kw",to_json(epow)},{"ac_voltage_min_pu",to_json(vmin)},{"ac_voltage_max_pu",to_json(vmax)},{"ac_voltage_min_bus",to_json(vminBus)},{"ac_voltage_max_bus",to_json(vmaxBus)},{"ac_voltage_min_non_slack_pu",to_json(vminNonSlack)},{"ac_voltage_max_non_slack_pu",to_json(vmaxNonSlack)},{"ac_voltage_min_non_slack_bus",to_json(vminNonSlackBus)},{"ac_voltage_max_non_slack_bus",to_json(vmaxNonSlackBus)},{"ac_grid_net_kw",to_json(acgrid)},{"ac_grid_reactive_kvar",to_json(acgridq)}}},{"renewables",std::move(renew)},{"electrolyzers",std::move(elys)},{"hydrogen",bj::object{{"production_kgph",to_json(hprod)},{"direct_kgph",to_json(hdirect)},{"demand_kgph",to_json(hdemand)},{"served_kgph",to_json(hserved)},{"shortage_kgph",to_json(hshort)},{"inventory_kg",to_json(hinv)},{"charge_kgph",to_json(hch)},{"discharge_kgph",to_json(hdis)},{"vent_kgph",to_json(hvent)},{"analysis",bj::object{{"totals_kg",bj::object{{"production",h2prod},{"direct_supply",h2direct},{"served",h2served},{"charged",std::accumulate(hch.begin(),hch.end(),0.0)*s.dt},{"discharged",std::accumulate(hdis.begin(),hdis.end(),0.0)*s.dt},{"shortage",h2short},{"vented",std::accumulate(hvent.begin(),hvent.end(),0.0)*s.dt}}},{"mass_balance_residuals",bj::object{{"inventory_kg",max_h2_inventory_residual},{"production_split_kgph",max_h2_production_split_residual},{"demand_balance_kgph",max_h2_demand_balance_residual}}}}}}},{"network",bj::object{{"ac_voltage_by_bus_pu",volts},{"ac_line_loading_by_line_ratio",loads},{"voltage_reference",bj::object{{"slack_bus",s.slack},{"slack_voltage_pu",s.slack_v},{"is_fixed_reference",true},{"overall_extrema_include_slack",true},{"preferred_operational_envelope","non-slack extrema"}}}}},{"ac_validation",bj::object{{"passed",acpass},{"min_voltage_pu",acvmin},{"max_voltage_pu",acvmax},{"min_non_slack_voltage_pu",nullable(acvminNonSlack)},{"max_non_slack_voltage_pu",nullable(acvmaxNonSlack)},{"min_non_slack_voltage_bus",nullable(acvminNonSlackBus)},{"max_non_slack_voltage_bus",nullable(acvmaxNonSlackBus)},{"slack_bus",s.slack},{"slack_voltage_pu",s.slack_v},{"slack_is_fixed_reference",true},{"overall_extrema_include_slack",true},{"max_line_loading_ratio",maxload},{"voltage_by_bus_pu",volts},{"line_loading_by_line_ratio",loads},{"periods",periods},{"max_fixed_point_residual",max_ac_residual}}},{"solver",bj::object{{"name","Native C++ constrained beam optimizer"},{"version",ENGINE_VERSION},{"termination_condition","native_feasible_search"},{"incumbent_objective",d.cost},{"best_bound",nullptr},{"mip_gap",nullptr},{"total_seconds",d.solve_ms/1000.0},{"model_size",bj::object{{"states_evaluated",d.evaluated},{"beam_width",d.beam_width}}}}},{"residuals",bj::object{{"max_constraint_violation",std::max({max_h2_inventory_residual,max_h2_production_split_residual,max_h2_demand_balance_residual})},{"max_variable_bound_violation",0.0},{"max_integrality_violation",0.0}}},{"special_residuals",bj::object{{"hydrogen_inventory_balance_kg",max_h2_inventory_residual},{"hydrogen_production_split_kgph",max_h2_production_split_residual},{"hydrogen_demand_balance_kgph",max_h2_demand_balance_residual},{"ac_fixed_point_residual",max_ac_residual},{"pwl_nonadjacent_lambda_weight",0.0}}},{"cost_breakdown",bj::object{{"total",d.cost}}},{"computation_audit",bj::object{{"engine","native_cpp"},{"mode",full?"complete":"quick"},{"operational_optimizer","deterministic constrained beam search"},{"exact_milp_certificate",false},{"front_end_synthetic_results",false},{"ac_validation_independent",true},{"hydrogen_mass_balance_checked",true},{"states_evaluated",d.evaluated},{"solve_ms",d.solve_ms}}}};out["objective_definitions"]=native_objective_definitions();out["metrics"].as_object()["multiobjective"].as_object()["voltage_deviation_pu_h"]=d.vdev;if(full){ppack["objective_definitions"]=native_objective_definitions();ppack["selection_rule"]=native_pareto_selection_rule();out["pareto"]=std::move(ppack);}return out;}

static bool extract_forecast_arrays(const bj::object& req,int periods,std::vector<double>&wind,std::vector<double>&pv,std::vector<double>&load,std::string&source);
static Scenario apply_power_forecast(const Scenario& raw,const std::vector<double>&wind,const std::vector<double>&pv,const std::vector<double>&load);

static bj::object no_day_ahead_candidate(const Scenario& s){
    const std::vector<double> off(s.elys.size(),0.0);
    bj::array issues;
    for(int t=0;t<s.periods;++t){
        std::vector<double> available;
        for(const auto& asset:s.renewables)available.push_back(asset.available[t]);
        const auto net=linear_network(s,t,off,0.0,available);
        const auto ac=ac_bfs_period(s,t,off,0.0,net.used_renew);
        if(net.feasible&&ac.passed)continue;
        double ac_min=s.validation_vmin;
        if(ac.vmin_bus)ac_min=std::max(ac_min,s.buses[s.bus_index.at(*ac.vmin_bus)].vmin);
        issues.emplace_back(bj::object{
            {"label",s.labels[t]},
            {"linear_passed",net.feasible},{"linear_min_voltage_pu",net.vmin},
            {"linear_min_voltage_bus",nullable(net.vmin_bus)},{"planning_v_min_pu",s.planning_vmin},
            {"ac_passed",ac.passed},{"ac_min_voltage_pu",ac.vmin},
            {"ac_min_voltage_bus",nullable(ac.vmin_bus)},{"validation_v_min_pu",ac_min},
            {"ac_grid_import_kw",std::max(0.0,ac.grid_p_kw)},{"grid_import_limit_kw",s.grid.import_limit},
        });
    }
    return bj::object{{"status","INFEASIBLE"},{"engine",ENGINE_VERSION},{"algorithm","NSGA-II"},
        {"infeasibility_proven",false},{"diagnostics",bj::object{
            {"network_baseline","forecast flow with electrolysis and compression set to zero"},
            {"network_baseline_failed_intervals",std::move(issues)}
        }}};
}

static bj::object run_optimize(const bj::object& req){
    Scenario raw=parse_scenario(obj(req,"scenario"));
    Scenario s=raw; std::vector<double>fw,fp,fl; std::string forecastSource; const bool forecastDriven=extract_forecast_arrays(req,raw.periods,fw,fp,fl,forecastSource);
    if(forecastDriven) s=apply_power_forecast(raw,fw,fp,fl);
    bj::object options; if(auto it=req.find("options");it!=req.end()&&it->value().is_object())options=it->value().as_object();
    std::string mode=str(options,"mode","quick");
    int beam=integer(options,"beam_width",mode=="complete"?300:300);
    if(auto it=options.find("epsilon_curtailment_kwh");it!=options.end() && (it->value().is_double()||it->value().is_int64()||it->value().is_uint64())){
        double eps=it->value().is_double()?it->value().as_double():(it->value().is_int64()?(double)it->value().as_int64():(double)it->value().as_uint64());
        SolveOpts o;o.beam_width=beam;o.epsilon_curt=std::max(0.0,eps);auto d=solve_dispatch(s,o);if(!d.feasible)return bj::object{{"status","INFEASIBLE"},{"engine",ENGINE_VERSION},{"forecast_driven_day_ahead",forecastDriven}};auto out=result_json(s,d,false); out["computation_audit"].as_object()["forecast_driven_day_ahead"]=forecastDriven; if(forecastDriven) out["computation_audit"].as_object()["forecast_source"]=forecastSource;
        out["pareto_selection"]=bj::object{{"selection","user_selected_epsilon_pareto_point"},{"epsilon_curtailment_kwh",eps},{"backend","native_cpp"}};
        return out;
    }
    if(mode!="complete"){
        const bool specialBenchmark=boolean(options,"minimize_curtailment",false)||num(options,"cost_budget_yuan",-1.0)>0;
        if(specialBenchmark){SolveOpts o;o.beam_width=beam;o.minimize_curtail=boolean(options,"minimize_curtailment",false);double cb=num(options,"cost_budget_yuan",-1.0);if(cb>0)o.cost_budget=cb;auto d=solve_dispatch(s,o);if(!d.feasible)return bj::object{{"status","INFEASIBLE"},{"engine",ENGINE_VERSION},{"forecast_driven_day_ahead",forecastDriven}};auto out=result_json(s,d,false);out["computation_audit"].as_object()["forecast_driven_day_ahead"]=forecastDriven;out["computation_audit"].as_object()["benchmark_search_only"]=true;if(forecastDriven)out["computation_audit"].as_object()["forecast_source"]=forecastSource;return out;}
        int population=std::max(28,integer(options,"population_size",36));int generations=std::max(12,integer(options,"generations",22));unsigned seed=(unsigned)std::max(1,integer(options,"random_seed",20260818));double crossover=clampd(num(options,"crossover_rate",0.88),0.0,1.0);double mutation=clampd(num(options,"mutation_rate",0.055),0.0001,0.5);auto ga=solve_nsga2(s,population,generations,seed,crossover,mutation);if(ga.front.empty())return no_day_ahead_candidate(s);auto out=result_json(s,ga.selected.dispatch,false);out["solver"]=bj::object{{"name","Native C++ NSGA-II Fast"},{"version",ENGINE_VERSION},{"termination_condition","generation_limit_reached"},{"total_seconds",ga.solve_ms/1000.0},{"model_size",bj::object{{"population_size",ga.population},{"generations",ga.generations},{"crossover_rate",crossover},{"mutation_rate",mutation},{"fitness_evaluations",ga.evaluations},{"seed_beam_width",ga.seed_beam_width},{"requested_beam_width",beam},{"requested_beam_width_consumed_by_quick_nsga",false}}}};auto&a=out["computation_audit"].as_object();a["operational_optimizer"]="NSGA-II fast multi-objective genetic algorithm";a["nsga2_population_size"]=ga.population;a["nsga2_generations"]=ga.generations;a["nsga2_random_seed"]=ga.seed;a["nsga2_crossover_rate"]=crossover;a["nsga2_mutation_rate"]=mutation;a["nsga2_fitness_evaluations"]=ga.evaluations;a["nsga2_seed_beam_width"]=ga.seed_beam_width;a["requested_beam_width"]=beam;a["requested_beam_width_consumed_by_quick_nsga"]=false;a["forecast_driven_day_ahead"]=forecastDriven;if(forecastDriven)a["forecast_source"]=forecastSource;return out;
    }
    int population=integer(options,"population_size",84);int generations=integer(options,"generations",72);unsigned seed=(unsigned)std::max(1,integer(options,"random_seed",20260818));double crossover=clampd(num(options,"crossover_rate",0.90),0.0,1.0);double mutation=clampd(num(options,"mutation_rate",0.045),0.0001,0.5);
    auto ga=solve_nsga2(s,population,generations,seed,crossover,mutation);if(ga.front.empty())return no_day_ahead_candidate(s);
    int requested=std::max(3,integer(options,"pareto_points",7));std::vector<GAIndividual>front=ga.front;
    if((int)front.size()>requested){std::vector<GAIndividual>sampled;sampled.reserve(requested);for(int i=0;i<requested;++i){size_t idx=(size_t)std::llround((double)i*(front.size()-1)/std::max(1,requested-1));sampled.push_back(front[idx]);}front.swap(sampled);}
    std::vector<bj::object>points;points.reserve(front.size());std::vector<std::pair<double,int>> candidate_rank;int selected=0;double selectedDist=INF;double cmin=INF,cmax=-INF,emin=INF,emax=-INF,vmin=INF,vmax=-INF;for(auto&x:front){cmin=std::min(cmin,x.dispatch.cost);cmax=std::max(cmax,x.dispatch.cost);emin=std::min(emin,x.dispatch.curt);emax=std::max(emax,x.dispatch.curt);vmin=std::min(vmin,x.dispatch.vdev);vmax=std::max(vmax,x.dispatch.vdev);}for(size_t i=0;i<front.size();++i){auto&x=front[i];double cn=(x.dispatch.cost-cmin)/std::max(1e-9,cmax-cmin),en=(x.dispatch.curt-emin)/std::max(1e-9,emax-emin),vn=(x.dispatch.vdev-vmin)/std::max(1e-12,vmax-vmin);double dist=std::sqrt(cn*cn+en*en+vn*vn);candidate_rank.emplace_back(dist,(int)i);if(dist<selectedDist){selectedDist=dist;selected=(int)i;}bj::object schedule;for(size_t e=0;e<s.elys.size();++e)schedule[s.elys[e].id]=to_json(x.dispatch.ely_power[e]);points.push_back(bj::object{{"id","G"+std::to_string((int)i+1)},{"objectives",bj::object{{"dispatch_cost_yuan",x.dispatch.cost},{"curtailment_kwh",x.dispatch.curt},{"voltage_deviation_pu2h",x.dispatch.vdev},{"voltage_deviation_pu_h",x.dispatch.vdev}}},{"schedule_kw",schedule},{"constraint_violation",x.violation},{"rank",0},{"ac_snapshot",bj::object{{"passed","validated_on_selection"}}}});}
    auto out=result_json(s,front[selected].dispatch,true,points,selected);
    const int nominalSelection=selected;
    if(str(out,"status")=="VALIDATION_FAILED"){
        std::sort(candidate_rank.begin(),candidate_rank.end());
        for(const auto& [score,index]:candidate_rank){
            if(index==nominalSelection)continue;
            auto checked=result_json(s,front[index].dispatch,true,points,index);
            if(str(checked,"status")=="AC_FEASIBLE_NATIVE"){
                selected=index;
                out=std::move(checked);
                break;
            }
        }
    }
    auto&pp=out["pareto"].as_object();pp["algorithm"]=bj::object{{"name","NSGA-II"},{"representation","discrete electrolyzer operating-level chromosome"},{"objectives",bj::array{"dispatch_cost_yuan","curtailment_kwh","voltage_deviation_pu2h"}},{"constraint_handling","feasibility-first domination + sequential unit-commitment repair"},{"population_size",ga.population},{"generations",ga.generations},{"crossover_rate",crossover},{"mutation_rate",mutation},{"random_seed",ga.seed},{"engine",ENGINE_VERSION},{"exact_global_optimum_certificate",false}};pp["search_audit"]=bj::object{{"fitness_evaluations",ga.evaluations},{"population_size",ga.population},{"generations",ga.generations},{"wall_seconds",ga.solve_ms/1000.0},{"pareto_candidates",(int)ga.front.size()},{"returned_points",(int)front.size()},{"automatic_ac_fallback",selected!=nominalSelection}};
    out["solver"]=bj::object{{"name","Native C++ NSGA-II"},{"version",ENGINE_VERSION},{"termination_condition","generation_limit_reached"},{"total_seconds",ga.solve_ms/1000.0},{"model_size",bj::object{{"population_size",ga.population},{"generations",ga.generations},{"fitness_evaluations",ga.evaluations},{"seed_beam_width",ga.seed_beam_width},{"requested_beam_width",beam},{"requested_beam_width_consumed_by_nsga",false}}}};
    auto&audit=out["computation_audit"].as_object();audit["operational_optimizer"]="NSGA-II multi-objective genetic algorithm";audit["nsga2_population_size"]=ga.population;audit["nsga2_generations"]=ga.generations;audit["nsga2_fitness_evaluations"]=ga.evaluations;audit["nsga2_seed_beam_width"]=ga.seed_beam_width;audit["requested_beam_width"]=beam;audit["requested_beam_width_consumed_by_nsga"]=false;audit["forecast_driven_day_ahead"]=forecastDriven;audit["exact_global_optimum_certificate"]=false;audit["front_end_synthetic_results"]=false;if(forecastDriven)audit["forecast_source"]=forecastSource;return out;
}
struct ForecastPack{
    std::vector<double> pred, low, high, backtest_pred, backtest_actual;
    double mae{}, rmse{}, mape{};
    int training_days{};
};

static std::vector<std::vector<double>> history_matrix_required(const bj::object& req,const char* key,int periods){
    auto hit=req.find("history");
    if(hit==req.end() || !hit->value().is_object()) throw std::runtime_error("historical wind/pv/load data are required before forecasting");
    const auto& ho=hit->value().as_object();
    auto it=ho.find(key);
    if(it==ho.end() || !it->value().is_array()) throw std::runtime_error(std::string("history missing ")+key);
    std::vector<std::vector<double>> out;
    for(const auto& day:it->value().as_array()){
        if(!day.is_array()) continue;
        auto row=nums(day.as_array());
        if((int)row.size()!=periods) continue;
        bool ok=true; for(double x:row) if(!std::isfinite(x)||x<0){ok=false;break;}
        if(ok) out.push_back(std::move(row));
    }
    if(out.size()<4) throw std::runtime_error(std::string("history ")+key+" requires at least 4 complete days for next-day forecast and backtest");
    return out;
}

static std::vector<double> predict_from_history(const std::vector<std::vector<double>>& hist,int end_exclusive,double cap=INF){
    const int T=(int)hist.front().size();
    if(end_exclusive<3) throw std::runtime_error("at least 3 historical days are required for seasonal forecast");
    std::vector<double> out(T,0.0);
    const auto& a=hist[end_exclusive-1];
    const auto& b=hist[end_exclusive-2];
    const auto& c=hist[end_exclusive-3];
    for(int t=0;t<T;++t){
        // Lightweight C++ day-ahead forecaster: same-hour seasonal EWMA plus a damped one-day trend.
        // It is intentionally transparent and deterministic so the forecast can be audited and reproduced.
        const double seasonal=.60*a[t]+.25*b[t]+.15*c[t];
        const double trend=.10*(a[t]-b[t]);
        out[t]=clampd(seasonal+trend,0,cap);
    }
    return out;
}

static ForecastPack seasonal_forecast(const std::vector<std::vector<double>>& hist,double cap=INF){
    ForecastPack f; const int D=(int)hist.size(),T=(int)hist.front().size(); f.training_days=D;
    f.pred=predict_from_history(hist,D,cap);                        // forecast the target/next day
    f.backtest_actual=hist.back();
    f.backtest_pred=predict_from_history(hist,D-1,cap);            // one-step historical backtest
    std::vector<std::vector<double>> residuals(T);
    for(int d=3;d<D;++d){
        auto ph=predict_from_history(hist,d,cap);
        for(int t=0;t<T;++t) residuals[t].push_back(hist[d][t]-ph[t]);
    }
    f.low.resize(T); f.high.resize(T);
    for(int t=0;t<T;++t){
        double sd=0,mean=0;
        if(!residuals[t].empty()){
            mean=std::accumulate(residuals[t].begin(),residuals[t].end(),0.0)/residuals[t].size();
            for(double x:residuals[t]) sd+=(x-mean)*(x-mean);
            sd=std::sqrt(sd/std::max<size_t>(1,residuals[t].size()));
        }
        f.low[t]=clampd(f.pred[t]-1.96*sd,0,cap);
        f.high[t]=clampd(f.pred[t]+1.96*sd,0,cap);
    }
    double se=0,ae=0,ape=0; int n=0,np=0;
    for(int t=0;t<T;++t){
        const double e=f.backtest_pred[t]-f.backtest_actual[t]; ae+=std::abs(e); se+=e*e; n++;
        if(std::abs(f.backtest_actual[t])>1e-6){ape+=std::abs(e/f.backtest_actual[t]);np++;}
    }
    f.mae=n?ae/n:0; f.rmse=n?std::sqrt(se/n):0; f.mape=np?ape/np*100:0;
    return f;
}

static std::vector<double> quarter_vector(const std::vector<double>&v){
    if(v.size()==96) return v;
    if(v.size()!=24) throw std::runtime_error("quarter_vector expects 24 or 96 samples");
    std::vector<double>o(96);
    // Hourly renewable/load/demand/tariff inputs are interval averages. A
    // zero-order hold preserves daily energy exactly; linear interpolation
    // would change the integral and bias every 15-minute rolling benchmark.
    for(int k=0;k<96;++k)o[k]=v[k/4];
    return o;
}

static bool extract_forecast_arrays(const bj::object& req,int periods,std::vector<double>&wind,std::vector<double>&pv,std::vector<double>&load,std::string&source){
    auto fit=req.find("forecast"); if(fit==req.end()||!fit->value().is_object()) return false;
    const auto& fo=fit->value().as_object();
    auto direct=[&](const char* key,std::vector<double>&out)->bool{
        auto it=fo.find(key); if(it==fo.end()||!it->value().is_array()) return false; out=nums(it->value().as_array()); return (int)out.size()==periods;
    };
    bool ok=direct("wind_kw",wind)&&direct("pv_kw",pv)&&direct("load_kw",load);
    if(!ok){
        auto nested=[&](const char* key,std::vector<double>&out)->bool{
            auto it=fo.find(key); if(it==fo.end()||!it->value().is_object()) return false;
            const auto& o=it->value().as_object(); auto jt=o.find("forecast"); if(jt==o.end()||!jt->value().is_array())return false;
            out=nums(jt->value().as_array()); return (int)out.size()==periods;
        };
        ok=nested("wind",wind)&&nested("pv",pv)&&nested("load",load);
    }
    if(ok){source=str(fo,"history_source",str(fo,"source","provided_day_ahead_forecast"));}
    return ok;
}

static bool extract_actual_arrays(const bj::object& req,int periods,std::vector<double>&wind,std::vector<double>&pv,std::vector<double>&load){
    auto ait=req.find("actual"); if(ait==req.end()||!ait->value().is_object()) return false;
    const auto& ao=ait->value().as_object();
    auto one=[&](const char* key,std::vector<double>&out)->bool{auto it=ao.find(key);if(it==ao.end()||!it->value().is_array())return false;out=nums(it->value().as_array());return (int)out.size()==periods;};
    return one("wind_kw",wind)&&one("pv_kw",pv)&&one("load_kw",load);
}

static Scenario apply_power_forecast(const Scenario& raw,const std::vector<double>&wind,const std::vector<double>&pv,const std::vector<double>&load){
    if((int)wind.size()!=raw.periods||(int)pv.size()!=raw.periods||(int)load.size()!=raw.periods) throw std::runtime_error("day-ahead forecast length mismatch");
    Scenario s=raw; double base_load=0,windcap=0,pvcap=0; for(auto&b:s.buses)base_load+=b.p_load; for(auto&r:s.renewables){if(r.kind=="wind")windcap+=r.rated;else if(r.kind=="pv")pvcap+=r.rated;}
    for(size_t ri=0;ri<s.renewables.size();++ri){auto&r=s.renewables[ri];const auto&pred=(r.kind=="wind"?wind:pv);const double cap=(r.kind=="wind"?windcap:pvcap);if(r.kind!="wind"&&r.kind!="pv")continue;const double share=cap>EPS?r.rated/cap:0.0;for(int t=0;t<s.periods;++t)r.available[t]=clampd(pred[t]*share,0,r.rated);}
    for(int t=0;t<s.periods;++t)s.load_mult[t]=base_load>EPS?std::max(0.0,load[t])/base_load:raw.load_mult[t];
    return s;
}

static bj::object forecast_json(const bj::object&req){
    Scenario s=parse_scenario(obj(req,"scenario"));
    std::vector<double>wind0(s.periods,0),pv0(s.periods,0);double windcap=0,pvcap=0;
    for(auto&r:s.renewables){if(r.kind=="wind")windcap+=r.rated;else if(r.kind=="pv")pvcap+=r.rated;}
    auto wh=history_matrix_required(req,"wind_kw",s.periods),ph=history_matrix_required(req,"pv_kw",s.periods),lh=history_matrix_required(req,"load_kw",s.periods);
    auto wf=seasonal_forecast(wh,windcap),pf=seasonal_forecast(ph,pvcap),lf=seasonal_forecast(lh,INF);
    auto one=[&](const ForecastPack&f){return bj::object{{"forecast",to_json(f.pred)},{"lower95",to_json(f.low)},{"upper95",to_json(f.high)},{"backtest_forecast",to_json(f.backtest_pred)},{"backtest_actual",to_json(f.backtest_actual)},{"training_days",f.training_days},{"metrics",bj::object{{"mae",f.mae},{"rmse",f.rmse},{"mape_pct",f.mape}}}};};
    bj::array labels;for(auto&x:s.labels)labels.push_back(bj::value(x));
    std::string historySource="user_imported_history"; auto hit=req.find("history"); if(hit!=req.end()&&hit->value().is_object()){const auto&ho=hit->value().as_object();auto mit=ho.find("_meta");if(mit!=ho.end()&&mit->value().is_object())historySource=str(mit->value().as_object(),"source",historySource);}
    return bj::object{{"status","OK"},{"engine",ENGINE_VERSION},{"method","same-hour seasonal EWMA (0.60/0.25/0.15) + damped one-day trend; 95% interval from historical residuals"},{"method_short","季节同小时 EWMA + 趋势修正"},{"history_source",historySource},{"history_days",(int)wh.size()},{"target_semantics","forecast is the next/target day and is used as the day-ahead dispatch boundary"},{"backtest_semantics","metrics compare a historical one-day-ahead backtest against the last imported history day"},{"labels",labels},{"wind",one(wf)},{"pv",one(pf)},{"load",one(lf)}};
}
static Scenario resample_quarter(const Scenario&s){Scenario q=s;q.periods=96;q.dt=.25;q.h2.decay=std::pow(std::max(0.0,1.0-q.h2.loss),q.dt);q.labels.clear();for(int k=0;k<96;++k){std::ostringstream z;z<<std::setw(2)<<std::setfill('0')<<(k/4)<<":"<<std::setw(2)<<std::setfill('0')<<((k%4)*15);q.labels.push_back(z.str());}q.load_mult=quarter_vector(s.load_mult);for(auto&r:q.renewables)r.available=quarter_vector(r.available);q.h2.demand=quarter_vector(s.h2.demand);q.grid.buy=quarter_vector(s.grid.buy);q.grid.sell=quarter_vector(s.grid.sell);for(auto&e:q.elys){e.min_up=std::max(1,(int)std::ceil(e.min_up*4.0));e.min_down=std::max(1,(int)std::ceil(e.min_down*4.0));e.initial_duration*=4;}return q;}
static Scenario slice_scenario(const Scenario&s,int start,int count,const std::vector<double>*wind_actual=nullptr,const std::vector<double>*pv_actual=nullptr,const std::vector<double>*load_actual=nullptr){Scenario q=s;q.periods=count;q.labels.assign(s.labels.begin()+start,s.labels.begin()+start+count);q.load_mult.assign(s.load_mult.begin()+start,s.load_mult.begin()+start+count);double windcap=0,pvcap=0;for(const auto&x:s.renewables){if(x.kind=="wind")windcap+=x.rated;else if(x.kind=="pv")pvcap+=x.rated;}for(auto&r:q.renewables){auto it=std::find_if(s.renewables.begin(),s.renewables.end(),[&](const Renewable&x){return x.id==r.id;});r.available.assign(it->available.begin()+start,it->available.begin()+start+count);if(r.kind=="wind"&&wind_actual){double share=windcap>EPS?r.rated/windcap:0;for(int k=0;k<count;++k)r.available[k]=std::min(r.rated,(*wind_actual)[start+k]*share);}if(r.kind=="pv"&&pv_actual){double share=pvcap>EPS?r.rated/pvcap:0;for(int k=0;k<count;++k)r.available[k]=std::min(r.rated,(*pv_actual)[start+k]*share);}}if(load_actual){double base=0;for(auto&b:s.buses)base+=b.p_load;for(int k=0;k<count;++k)q.load_mult[k]=base>0?(*load_actual)[start+k]/base:q.load_mult[k];}q.h2.demand.assign(s.h2.demand.begin()+start,s.h2.demand.begin()+start+count);q.grid.buy.assign(s.grid.buy.begin()+start,s.grid.buy.begin()+start+count);q.grid.sell.assign(s.grid.sell.begin()+start,s.grid.sell.begin()+start+count);return q;}

static std::vector<bool> observed_channel(const bj::value& source, const char* key, int periods){
    std::vector<bool> observed(periods, true);
    if(!source.is_object())return observed;
    const auto* mask=source.as_object().if_contains("slot_observed");
    if(!mask)return observed;
    const auto* channel=mask->is_object()?mask->as_object().if_contains(key):nullptr;
    if(!channel||!channel->is_array()||channel->as_array().size()!=observed.size())
        throw std::runtime_error("invalid rolling observation mask");
    for(int i=0;i<periods;++i)observed[i]=channel->as_array()[i].as_bool();
    return observed;
}

static std::optional<double> recent_relative_bias(const std::vector<double>&forecast,const std::vector<double>&actual,
                                                 const std::vector<bool>&available,int observed_exclusive,double floor){
    const int start=std::max(0,observed_exclusive-8);
    double weight_sum=0.0,error_sum=0.0;
    for(int i=observed_exclusive-1;i>=start;--i){
        if(!available[i]||forecast[i]<floor)continue;
        double weight=std::pow(0.72,observed_exclusive-1-i);
        error_sum+=weight*clampd(actual[i]/forecast[i]-1.0,-0.8,0.8);
        weight_sum+=weight;
    }
    return weight_sum>EPS?std::optional<double>(error_sum/weight_sum):std::nullopt;
}

static void accumulate_forecast_error(std::optional<double>& error, const std::vector<double>& forecast,
                                      const std::vector<double>& actual, const std::vector<bool>& available,
                                      int i, double floor){
    if(i<0||!available[i]||std::max(forecast[i],actual[i])<floor)return;
    // Display a finite relative error even for unexpected generation from a
    // forecast near zero. The floor prevents night-time noise dominating.
    error=std::max(error.value_or(0.0),std::abs(actual[i]-forecast[i])/std::max(forecast[i],floor));
}

static DispatchResult dispatch_from_confirmed_day_ahead(const Scenario& s,const bj::object& req){
    auto it=req.find("day_ahead_schedule");
    if(it==req.end()||!it->value().is_object()) throw std::runtime_error("confirmed day-ahead schedule is required before intraday MPC");
    const auto& schedule=it->value().as_object();
    DispatchResult d; d.feasible=true; d.ely_power.assign(s.elys.size(),std::vector<double>(s.periods,0)); d.h2.resize(s.periods); d.lin.resize(s.periods);
    for(size_t e=0;e<s.elys.size();++e){
        auto jt=schedule.find(s.elys[e].id);
        if(jt==schedule.end()||!jt->value().is_array()) throw std::runtime_error("confirmed day-ahead schedule missing electrolyzer "+s.elys[e].id);
        auto vals=nums(jt->value().as_array());
        if((int)vals.size()!=s.periods) throw std::runtime_error("confirmed day-ahead schedule length mismatch for "+s.elys[e].id);
        for(int t=0;t<s.periods;++t){if(!std::isfinite(vals[t])||vals[t]<-1e-7||vals[t]>s.elys[e].p_bp.back()+1e-7)throw std::runtime_error("confirmed day-ahead schedule contains out-of-range power for "+s.elys[e].id);if(vals[t]>EPS&&vals[t]<s.elys[e].p_bp.front()-1e-6){d.feasible=false;d.infeasible_reason="confirmed day-ahead schedule violates electrolyzer minimum stable power";d.replay_constraints=minimum_power_constraints(s,e,t,vals[t],"confirmed_day_ahead");return d;}d.ely_power[e][t]=std::max(0.0,vals[t]);}
    }
    double inv=s.h2.sinit; std::vector<double> prev(s.elys.size()); std::vector<int> scheduleAge(s.elys.size()); for(size_t e=0;e<s.elys.size();++e){prev[e]=s.elys[e].initial_power;scheduleAge[e]=s.elys[e].initial_on?std::max(1,s.elys[e].initial_duration):-std::max(1,s.elys[e].initial_duration);}
    for(int t=0;t<s.periods;++t){for(size_t e=0;e<s.elys.size();++e){if(!transition_ok(s.elys[e],prev[e],d.ely_power[e][t],scheduleAge[e],s.dt)){d.feasible=false;d.infeasible_reason="confirmed day-ahead schedule violates electrolyzer transition limits";d.replay_constraints=transition_constraints(s,e,t,prev[e],d.ely_power[e][t],scheduleAge[e],"confirmed_day_ahead");return d;}} 
        double prod=0; for(size_t e=0;e<s.elys.size();++e)prod+=interp_h2(s.elys[e],d.ely_power[e][t]);
        d.h2[t]=h2_step(s,inv,prod,t); inv=d.h2[t].inventory;
        if(!h2_inventory_in_bounds(s,inv)){
            d.feasible=false;
            d.infeasible_reason="confirmed day-ahead schedule violates hydrogen inventory bounds after leakage";
            d.replay_constraints=bj::object{{"passed",false},{"stage","confirmed_day_ahead"},{"first_invalid_period",t},{"label",s.labels[t]},{"inventory_kg",inv},{"storage_min_kg",s.h2.smin},{"storage_max_kg",s.h2.smax}};
            return d;
        }
        std::vector<double> used(s.renewables.size()); for(size_t r=0;r<used.size();++r)used[r]=s.renewables[r].available[t];
        std::vector<double> pnow; for(size_t e=0;e<s.elys.size();++e)pnow.push_back(d.ely_power[e][t]);
        d.lin[t]=linear_network(s,t,pnow,d.h2[t].compressor,used);
        if(!d.lin[t].feasible)d.feasible=false;
        for(size_t e=0;e<s.elys.size();++e){scheduleAge[e]=next_age(scheduleAge[e],prev[e]>EPS,d.ely_power[e][t]>EPS);prev[e]=d.ely_power[e][t];}
    }
    if(inv<s.h2.sterm-1e-6){
        d.feasible=false;
        d.infeasible_reason="confirmed day-ahead schedule violates hydrogen terminal inventory minimum";
        d.replay_constraints=bj::object{{"passed",false},{"stage","confirmed_day_ahead"},{"terminal_inventory_kg",inv},{"storage_terminal_min_kg",s.h2.sterm}};
    }
    return d;
}

struct RealtimeBalanceResult {
    double residual_kw{};
    std::vector<double> power_kw;
    std::vector<double> delta_kw;
    bj::object rejection;
    bool interval_redispatch{false};
    // False when the executed action is the least-violating legal one because no admissible
    // action could meet every limit under the actual boundary. Never reported as feasible.
    bool limits_respected{true};
    double network_excess{0.0},reserve_shortfall_kg{0.0};
};

static RealtimeBalanceResult apply_realtime_balance(
    const Scenario& s,
    const std::vector<double>& initial_power_kw,
    double requested_balance_kw,
    double response_interval_seconds
) {
    RealtimeBalanceResult out;
    out.power_kw = initial_power_kw;
    out.delta_kw.assign(s.elys.size(), 0.0);
    double rem = requested_balance_kw;
    std::vector<int> order;
    for(size_t e=0;e<s.elys.size();++e) if(s.elys[e].kind=="PEM") order.push_back((int)e);
    for(size_t e=0;e<s.elys.size();++e) if(s.elys[e].kind!="PEM") order.push_back((int)e);
    const double interval = std::max(0.0, response_interval_seconds);
    for(int ei:order){
        const auto& dev=s.elys[ei];
        double old=out.power_kw[ei], mx=dev.p_bp.back(), mn=dev.p_bp.front();
        double rampup=std::max(0.0,dev.ru*interval/3600.0), rampdn=std::max(0.0,dev.rd*interval/3600.0);
        // PEM is considered first, but neither technology can bypass the
        // configured ramp rate. This remains a control-reference allocator,
        // not an electrochemical transient or start/stop-duration model.
        if(rem>0){
            double inc=std::min({rem,std::max(0.0,mx-old),rampup});
            if(old<=EPS)inc=std::min(inc,std::max(0.0,dev.startup_ramp));
            // Do not start an off actuator at an unstable positive power or
            // overshoot the requested absorption merely to reach its minimum.
            if(old<=EPS&&inc<mn-1e-6)inc=0.0;
            out.power_kw[ei]+=inc;
            rem-=inc;
        } else if(rem<0){
            double floor=old>EPS?mn:0.0;
            double dec=std::min({-rem,std::max(0.0,old-floor),rampdn});
            out.power_kw[ei]-=dec;
            rem+=dec;
        }
        out.delta_kw[ei]=out.power_kw[ei]-old;
    }
    out.residual_kw=rem;
    return out;
}


// The fast controller shares the same inherited interval/ramp budget as MPC.
// Search only inside its physical response-time box; never clip an invalid
// command or relax a network/tank bound merely to complete a replay.
// Necessary reachability reserve, not a promise of future network feasibility.
// Use rated maximum production (optimistic), tank rates/efficiencies and leakage
// to avoid spending inventory that cannot be recovered before the hard day-end
// target. No future actual power/weather measurements enter this calculation.
static std::vector<double> terminal_inventory_reserve(const Scenario& s){
    std::vector<double> reserve(s.periods+1,s.h2.smin);
    reserve.back()=s.h2.sterm;
    double maximumProduction=0.0;
    for(const auto& e:s.elys)maximumProduction+=interp_h2(e,e.p_bp.back());
    for(int t=s.periods-1;t>=0;--t){
        const double surplus=maximumProduction-s.h2.demand[t];
        double needed=reserve[t+1];
        if(surplus>=0.0)needed-=std::min(surplus,s.h2.chmax)*s.h2.eta_ch*s.dt;
        else if(needed>s.h2.smin+1e-6)needed+=std::min(-surplus,s.h2.dismax)*s.dt/std::max(EPS,s.h2.eta_dis);
        reserve[t]=std::max(s.h2.smin,needed/std::max(EPS,s.h2.decay));
    }
    return reserve;
}

#include "interval_safety.hpp"

static bj::object response_benchmark_json(const bj::object& req){
    Scenario s=parse_scenario(obj(req,"scenario"));
    bj::object options;if(auto it=req.find("options");it!=req.end()&&it->value().is_object())options=it->value().as_object();
    double total=0.0;for(const auto&e:s.elys)if(!e.p_bp.empty())total+=e.p_bp.back();
    if(total<=EPS)return bj::object{{"status","NO_FLEXIBLE_ELECTROLYZER"},{"engine",ENGINE_VERSION},{"response_model","no electrolyzer actuator"}};
    double initial_fraction=clampd(num(options,"initial_load_fraction",0.50),0.05,0.90);
    double disturbance_ratio=clampd(num(options,"disturbance_ratio",0.15),0.01,0.45);
    double requested=total*disturbance_ratio;
    std::vector<double> initial(s.elys.size(),0.0);for(size_t e=0;e<s.elys.size();++e)initial[e]=s.elys[e].p_bp.back()*initial_fraction;
    std::vector<double> intervals{1,5,15,30,60,300,900,1800,3600};
    bj::array curve;double settling=-1.0;double oneSec=0.0,sixtySec=0.0;
    for(double sec:intervals){auto r=apply_realtime_balance(s,initial,requested,sec);double absorbed=requested-r.residual_kw;double pct=requested>EPS?clampd(absorbed/requested*100.0,0.0,100.0):100.0;if(sec==1)oneSec=pct;if(sec==60)sixtySec=pct;if(settling<0&&pct>=95.0)settling=sec;curve.push_back(bj::object{{"seconds",sec},{"absorbed_kw",absorbed},{"absorption_pct",pct},{"residual_kw",r.residual_kw}});}
    return bj::object{{"status","OK"},{"engine",ENGINE_VERSION},{"response_model","PEM-priority control-reference allocation; all devices obey configured ramp rates; not electrochemical transient simulation"},{"initial_load_fraction",initial_fraction},{"requested_step_kw",requested},{"one_second_absorption_pct",oneSec},{"sixty_second_absorption_pct",sixtySec},{"settling_seconds_95",settling},{"curve",std::move(curve)}};
}

struct IntradayForecastIssue {
    int start{};
    std::vector<double> wind, pv, load;
};

constexpr int INTRADAY_DAY_STEPS=96;
constexpr int INTRADAY_FORECAST_STEPS=16;
constexpr int INTRADAY_MPC_STEPS=8;

template <class T>
static void append_next_day_prefix(std::vector<T>& values){
    for(int i=0;i<INTRADAY_MPC_STEPS-1;++i){
        T value=values[i];
        values.push_back(std::move(value));
    }
}

static void extend_intraday_planning_day(Scenario& planning){
    append_next_day_prefix(planning.load_mult);
    append_next_day_prefix(planning.h2.demand);
    append_next_day_prefix(planning.grid.buy);
    append_next_day_prefix(planning.grid.sell);
    for(auto& asset:planning.renewables)append_next_day_prefix(asset.available);
    for(int i=0;i<INTRADAY_MPC_STEPS-1;++i)planning.labels.push_back("次日 "+planning.labels[i]);
    planning.periods=static_cast<int>(planning.labels.size());
}

static std::vector<IntradayForecastIssue> read_intraday_issues(const bj::array& issues){
    std::vector<IntradayForecastIssue> out;
    int previous=-1;
    for(const auto& item:issues){
        const auto& issue=item.as_object();
        const int start=integer(issue,"start_index",-1);
        if(start<=previous||start>=INTRADAY_DAY_STEPS)throw std::runtime_error("invalid intraday forecast issue start");
        auto channel=[&](const char* key){
            auto values=nums(arr(issue,key));
            if(static_cast<int>(values.size())!=INTRADAY_FORECAST_STEPS||std::any_of(values.begin(),values.end(),
                [](double value){return !std::isfinite(value)||value<0;}))
                throw std::runtime_error("invalid intraday forecast issue channel");
            return values;
        };
        out.push_back({start,channel("wind_kw"),channel("pv_kw"),channel("load_kw")});
        previous=start;
    }
    return out;
}

static bj::object multiscale_json(const bj::object&req){
    struct RollingProgressScope{~RollingProgressScope(){active_rolling_index=-1;active_rolling_total=0;}}progressScope;
    Scenario raw=parse_scenario(obj(req,"scenario"));bj::object options;if(auto it=req.find("options");it!=req.end()&&it->value().is_object())options=it->value().as_object();
    double trigger=num(options,"trigger_pct",3.0)/100.0;int mpcPop=std::max(24,integer(options,"mpc_population_size",28)),mpcGen=std::max(10,integer(options,"mpc_generations",12));int horizon=std::max(4,std::min(16,integer(options,"mpc_horizon_steps",8)));double realtime_interval_seconds=std::max(0.1,num(options,"realtime_response_seconds",60.0));int rollingSteps=std::max(1,std::min(96,integer(options,"rolling_steps",96)));
    std::vector<double>wind0(raw.periods,0),pv0(raw.periods,0);double base0=0;for(auto&b:raw.buses)base0+=b.p_load;for(auto&r:raw.renewables){for(int t=0;t<raw.periods;++t){if(r.kind=="wind")wind0[t]+=r.available[t];else if(r.kind=="pv")pv0[t]+=r.available[t];}}
    std::vector<double>load0(raw.periods);for(int t=0;t<raw.periods;++t)load0[t]=base0*raw.load_mult[t];
    std::vector<double>dayWind,dayPv,dayLoad;std::string forecastSource;
    if(!extract_forecast_arrays(req,raw.periods,dayWind,dayPv,dayLoad,forecastSource)) throw std::runtime_error("day-ahead wind/PV/load forecast is required before intraday MPC");
    Scenario hourly=apply_power_forecast(raw,dayWind,dayPv,dayLoad);
    auto st=Clock::now();auto da=dispatch_from_confirmed_day_ahead(hourly,req);da.solve_ms=num(options,"dayahead_ms",0.0);if(!da.feasible)return bj::object{{"status","INFEASIBLE_DAY_AHEAD_SCHEDULE"},{"engine",ENGINE_VERSION},{"reason",da.infeasible_reason},{"replay_constraints",da.replay_constraints}};
    Scenario q=resample_quarter(hourly);
    const auto terminalReserve=terminal_inventory_reserve(q);
    const auto windf=quarter_vector(dayWind),pvf=quarter_vector(dayPv),loadf=quarter_vector(dayLoad);
    const auto issueInput=req.find("intraday_forecast_issues");
    const bool usePublishedForecast=issueInput!=req.end();
    const auto issues=usePublishedForecast?read_intraday_issues(issueInput->value().as_array()):std::vector<IntradayForecastIssue>{};
    const auto* controlInput=req.if_contains("prior_live_controls");
    const auto* priorControls=controlInput?&controlInput->as_array():nullptr;
    bj::array liveControls;
    int newMpcSolves=0;
    size_t nextIssue=0;
    const IntradayForecastIssue* activeIssue=nullptr;
    Scenario planning=q;
    auto planningWind=windf,planningPv=pvf,planningLoad=loadf;
    if(usePublishedForecast){
        extend_intraday_planning_day(planning);
        append_next_day_prefix(planningWind);
        append_next_day_prefix(planningPv);
        append_next_day_prefix(planningLoad);
    }
    // In simulation/backtest mode the scenario target-day curves are the realised measurements.
    // A live caller may override all 96 quarter-hour actual arrays; rollingSteps ensures
    // measurements beyond the current live interval are never consumed by the controller.
    std::vector<double>winda=quarter_vector(wind0),pva=quarter_vector(pv0),loada=quarter_vector(load0);
    std::vector<double>liveWind,livePv,liveLoad; bool externalActual=extract_actual_arrays(req,96,liveWind,livePv,liveLoad);
    if(externalActual){winda=std::move(liveWind);pva=std::move(livePv);loada=std::move(liveLoad);}
    bj::value actualSource=externalActual?bj::value("external_measurement_series"):bj::value("scenario_target_day_simulation");
    if(auto ait=req.find("actual_source");ait!=req.end()) actualSource=ait->value();
    const auto windObserved=observed_channel(actualSource,"wind_kw",96);
    const auto pvObserved=observed_channel(actualSource,"pv_kw",96);
    const auto loadObserved=observed_channel(actualSource,"load_kw",96);
    for(int k=0;k<96;++k){
        if(!windObserved[k])winda[k]=windf[k];
        if(!pvObserved[k])pva[k]=pvf[k];
        if(!loadObserved[k])loada[k]=loadf[k];
    }
    std::vector<std::vector<double>>baseq(hourly.elys.size(),std::vector<double>(96));for(size_t e=0;e<hourly.elys.size();++e)for(int k=0;k<96;++k)baseq[e][k]=da.ely_power[e][std::min(23,k/4)];std::vector<std::vector<double>>mpc=baseq;
    std::vector<double>inv(96,0),vmin(96,0),vmax(96,0),rtResidual(96,0),rtRequested(96,0),rollWind=windf,rollPv=pvf,rollLoad=loadf;std::vector<std::optional<double>>vminNonSlack(96),vmaxNonSlack(96);std::vector<std::optional<int>>vminNonSlackBus(96),vmaxNonSlackBus(96);double current_inv=hourly.h2.sinit;std::vector<double>current_p(hourly.elys.size());std::vector<int>age(hourly.elys.size());for(size_t e=0;e<current_p.size();++e){current_p[e]=hourly.elys[e].initial_power;age[e]=hourly.elys[e].initial_on?std::max(1,hourly.elys[e].initial_duration*4):-std::max(1,hourly.elys[e].initial_duration*4);}
    std::vector<int>triggers;std::vector<double>mpc_ms;double rt_us_total=0;int rt_count=0,scheduled_ok=0,fallbacks=0;bj::array events,windows;
    // Intervals where the actual boundary left no admissible action inside the limits. The run
    // continues with the least-violating legal action and lists every such interval here.
    bj::array limitViolations;bool degraded=false;
    std::vector<H2Step>executedHydrogen(rollingSteps);
    std::vector<NetworkEval>executedNetwork(rollingSteps);
    int lastObserved=-1;
    for(int k=0;k<rollingSteps;++k){
        check_compute_budget();active_rolling_index=k;active_rolling_total=rollingSteps;
        emit_progress("native_rolling_start",k,rollingSteps,std::string("滚动窗口 ")+std::to_string(k+1)+"/"+std::to_string(rollingSteps));
        const int observed=k; // measurements [0, k-1] are available before solving interval k; no future leakage.
        const auto windBias=recent_relative_bias(windf,winda,windObserved,observed,5.0);
        const auto pvBias=recent_relative_bias(pvf,pva,pvObserved,observed,20.0);
        const auto loadBias=recent_relative_bias(loadf,loada,loadObserved,observed,5.0);
        const double bw=windBias.value_or(0.0),bp=pvBias.value_or(0.0),bl=loadBias.value_or(0.0);
        std::optional<double> priorError;
        accumulate_forecast_error(priorError,usePublishedForecast?rollWind:windf,winda,windObserved,k-1,5.0);
        accumulate_forecast_error(priorError,usePublishedForecast?rollPv:pvf,pva,pvObserved,k-1,20.0);
        accumulate_forecast_error(priorError,usePublishedForecast?rollLoad:loadf,loada,loadObserved,k-1,5.0);
        const bj::value priorErrorPct=priorError?bj::value(*priorError*100):bj::value(nullptr);
        const double priorVoltage=(k>0&&vminNonSlack[k-1]&&vmaxNonSlack[k-1])?std::max(std::abs(*vminNonSlack[k-1]-1.0),std::abs(*vmaxNonSlack[k-1]-1.0)):0.0;
        const bool event_trigger=std::max(priorError.value_or(0.0),priorVoltage)>trigger;
        const int count=usePublishedForecast?INTRADAY_MPC_STEPS:std::min(horizon,96-k);
        auto wupd=planningWind,pupd=planningPv,lupd=planningLoad;
        if(usePublishedForecast){
            while(nextIssue<issues.size()&&issues[nextIssue].start<=k)activeIssue=&issues[nextIssue++];
            if(activeIssue&&k>=activeIssue->start+static_cast<int>(activeIssue->wind.size()))activeIssue=nullptr;
            if(activeIssue){
                const int first=k-activeIssue->start;
                const int covered=std::min(count,static_cast<int>(activeIssue->wind.size())-first);
                for(int j=0;j<covered;++j){
                    wupd[k+j]=activeIssue->wind[first+j];
                    pupd[k+j]=activeIssue->pv[first+j];
                    lupd[k+j]=activeIssue->load[first+j];
                }
            }
        }else{
            for(int j=k;j<k+count;++j){
                const double decay=std::exp(-0.30*(j-k));
                wupd[j]=std::max(0.0,windf[j]*(1+bw*decay));
                pupd[j]=std::max(0.0,pvf[j]*(1+bp*decay));
                lupd[j]=std::max(0.0,loadf[j]*(1+bl*decay));
            }
        }
        rollWind[k]=wupd[k];rollPv[k]=pupd[k];rollLoad[k]=lupd[k];
        if(usePublishedForecast){
            if(!windObserved[k])winda[k]=rollWind[k];
            if(!pvObserved[k])pva[k]=rollPv[k];
            if(!loadObserved[k])loada[k]=rollLoad[k];
        }
        Scenario h=slice_scenario(planning,k,count,&wupd,&pupd,&lupd);h.h2.sinit=current_inv;
        double ref_terminal=current_inv;if(!da.h2.empty()){int href=std::min(23,(k+count-1)/4);ref_terminal=da.h2[href].inventory;}
        // Track the confirmed day-ahead inventory softly, while protecting
        // the necessary reachability reserve and the actual day-end target hard.
        const bool crossesMidnight=k+count>INTRADAY_DAY_STEPS;
        h.h2.sterm=crossesMidnight?h.h2.smin:terminalReserve[k+count];
        if(crossesMidnight){
            h.h2.midnight_index=INTRADAY_DAY_STEPS-1-k;
            h.h2.midnight_min=hourly.h2.sterm;
        }
        for(size_t e=0;e<h.elys.size();++e){h.elys[e].initial_power=current_p[e];h.elys[e].initial_on=current_p[e]>EPS;h.elys[e].initial_duration=std::max(1,std::abs(age[e]));}
        int localPop=event_trigger?std::max(mpcPop,36):mpcPop;
        int localGen=event_trigger?std::max(mpcGen,16):mpcGen;
        unsigned localSeed=(unsigned)(20260818u + (unsigned)k*7919u + (event_trigger?104729u:0u));
        const auto* saved=priorControls&&k<static_cast<int>(priorControls->size())?&(*priorControls)[k].as_object():nullptr;
        std::vector<double> nominal(h.elys.size(),0.0), preview;
        bool mpcFeasible=false;
        double elapsed=0.0;
        if(saved){
            nominal=nums(arr(*saved,"nominal"));
            preview=nums(arr(*saved,"preview"));
            if(nominal.size()!=h.elys.size())throw std::runtime_error("invalid saved live MPC state");
            mpcFeasible=boolean(*saved,"mpc_feasible",false);
            elapsed=num(*saved,"mpc_solve_ms");
        }else{
            auto gaMpc=solve_nsga2(h,localPop,localGen,localSeed,0.88,0.060,ref_terminal,55.0);
            ++newMpcSolves;
            elapsed=gaMpc.solve_ms;
            mpcFeasible=!gaMpc.front.empty()&&gaMpc.selected.dispatch.feasible;
            if(mpcFeasible){
                preview.assign(count,0.0);
                const auto& power=gaMpc.selected.dispatch.ely_power;
                for(size_t e=0;e<power.size();++e){
                    nominal[e]=power[e][0];
                    for(int j=0;j<count;++j)preview[j]+=power[e][j];
                }
            }else{
                for(size_t e=0;e<nominal.size();++e)nominal[e]=baseq[e][k];
            }
        }
        mpc_ms.push_back(elapsed);
        if(mpcFeasible){scheduled_ok++;if(event_trigger)triggers.push_back(k);}else{fallbacks++;}
        bj::array wl,ww,wp,wload,aw,ap,al;for(int j=k;j<k+count;++j){wl.push_back(bj::value(planning.labels[j]));ww.push_back(wupd[j]);wp.push_back(pupd[j]);wload.push_back(lupd[j]);aw.push_back(j==k&&windObserved[j]?bj::value(winda[j]):bj::value(nullptr));ap.push_back(j==k&&pvObserved[j]?bj::value(pva[j]):bj::value(nullptr));al.push_back(j==k&&loadObserved[j]?bj::value(loada[j]):bj::value(nullptr));}
        windows.push_back(bj::object{{"index",k},{"label",q.labels[k]},{"observed_through",lastObserved>=0?q.labels[lastObserved]:"none"},{"labels",wl},{"wind_forecast_kw",ww},{"pv_forecast_kw",wp},{"load_forecast_kw",wload},{"wind_actual_kw",aw},{"pv_actual_kw",ap},{"load_actual_kw",al},{"wind_bias",nullable(windBias)},{"pv_bias",nullable(pvBias)},{"load_bias",nullable(loadBias)},{"prior_forecast_error_pct",priorErrorPct},{"prior_voltage_deviation_pct",priorVoltage*100},{"event_trigger",event_trigger},{"optimizer","NSGA-II MPC"},{"population_size",localPop},{"generations",localGen},{"solve_ms",elapsed},{"feasible",mpcFeasible}});
        if(usePublishedForecast){
            auto& window=windows.back().as_object();
            window["forecast_issue_start_index"]=activeIssue?bj::value(activeIssue->start):bj::value(nullptr);
            window["wind_bias"]=nullptr;
            window["pv_bias"]=nullptr;
            window["load_bias"]=nullptr;
            window["mpc_reused"]=saved!=nullptr;
            window["inventory_before_kg"]=current_inv;
            window["inherited_power_kw"]=to_json(current_p);
            if(mpcFeasible)window["planned_electrolyzer_kw"]=to_json(preview);
        }
        if(windObserved[k]||pvObserved[k]||loadObserved[k])lastObserved=k;
        events.push_back(bj::object{{"index",k},{"label",q.labels[k]},{"forecast_error_pct",priorErrorPct},{"voltage_deviation_pct",priorVoltage*100},{"optimizer","NSGA-II MPC"},{"solve_ms",elapsed},{"horizon_steps",count},{"action",mpcFeasible?(event_trigger?"EVENT_TRIGGERED_NSGA2_MPC":"SCHEDULED_NSGA2_MPC"):"DAY_AHEAD_FALLBACK"},{"feasible",mpcFeasible}});
        // Actual measurement for interval k arrives after the MPC action; local feedback absorbs the remaining instantaneous mismatch.
        auto rt0=Clock::now();
        double delta=(windObserved[k]?winda[k]-rollWind[k]:0.0)
                    +(pvObserved[k]?pva[k]-rollPv[k]:0.0)
                    -(loadObserved[k]?loada[k]-rollLoad[k]:0.0);
        auto rtInitial=saved?nums(arr(*saved,"power_kw")):nominal;
        if(rtInitial.size()!=nominal.size())throw std::runtime_error("invalid saved live feedback state");
        Scenario observedCase=q;double observedBase=0;for(const auto&bus:q.buses)observedBase+=bus.p_load;
        if(observedBase>EPS)observedCase.load_mult[k]=loada[k]/observedBase;
        double observedWindCap=0,observedPvCap=0;for(const auto&r:q.renewables){if(r.kind=="wind")observedWindCap+=r.rated;else if(r.kind=="pv")observedPvCap+=r.rated;}
        for(auto&r:observedCase.renewables){if(r.kind=="wind")r.available[k]=observedWindCap>EPS?std::min(r.rated,winda[k]*r.rated/observedWindCap):0;else if(r.kind=="pv")r.available[k]=observedPvCap>EPS?std::min(r.rated,pva[k]*r.rated/observedPvCap):0;}
        bool rtFeasible=false,rtFiltered=false;
        RealtimeBalanceResult rt;
        if(saved&&k<rollingSteps-1){
            rt.power_kw=rtInitial;
            rt.residual_kw=num(*saved,"residual_kw");
            rt.interval_redispatch=boolean(*saved,"interval_redispatch",false);
            rt.limits_respected=boolean(*saved,"limits_respected",true);
            rt.rejection=obj(*saved,"rejection");
            rtFiltered=boolean(*saved,"safety_filtered",false);
            rtFeasible=true;
        }else{
            double remaining=delta;
            for(size_t e=0;e<nominal.size();++e)remaining-=rtInitial[e]-nominal[e];
            rt=safe_realtime_balance(observedCase,k,current_inv,current_p,age,rtInitial,remaining,
                realtime_interval_seconds,terminalReserve[k+1],rtFeasible,rtFiltered);
        }
        double localResponseUs=std::chrono::duration<double,std::micro>(Clock::now()-rt0).count();
        if(!rtFeasible&&!saved){
            // Re-plan the current interval from actual inherited state. This
            // is explicitly NOT a successful seconds-scale local response.
            rt=safe_realtime_balance(observedCase,k,current_inv,current_p,age,rtInitial,delta,
                realtime_interval_seconds,terminalReserve[k+1],rtFeasible,rtFiltered,true);
        }
        if(!rtFeasible)return bj::object{{"status","INFEASIBLE_INTRADAY_EXECUTION"},{"engine",ENGINE_VERSION},
            {"reason","no executable current-interval candidate satisfies joint device, inventory and actual-network constraints"},
            {"replay_constraints",rt.rejection}};
        if(priorControls){
            liveControls.push_back(bj::object{{"nominal",to_json(nominal)},{"preview",to_json(preview)},
                {"mpc_feasible",mpcFeasible},{"mpc_solve_ms",elapsed},{"power_kw",to_json(rt.power_kw)},
                {"residual_kw",rt.residual_kw},{"interval_redispatch",rt.interval_redispatch},
                {"limits_respected",rt.limits_respected},{"safety_filtered",rtFiltered},{"rejection",rt.rejection}});
        }
        windows.back().as_object()["realtime_safety_feasible"]=rtFeasible;
        windows.back().as_object()["realtime_safety_filtered"]=rtFiltered;
        windows.back().as_object()["terminal_reachability_reserve_kg"]=terminalReserve[k+1];
        windows.back().as_object()["execution_method"]=rt.interval_redispatch?"ACTUAL_INTERVAL_REDISPATCH":"MPC_WITH_BOUNDED_LOCAL_FEEDBACK";
        windows.back().as_object()["seconds_response_accepted"]=!rt.interval_redispatch;
        events.back().as_object()["execution_method"]=rt.interval_redispatch?"ACTUAL_INTERVAL_REDISPATCH":"MPC_WITH_BOUNDED_LOCAL_FEEDBACK";
        windows.back().as_object()["final_execution_feasible"]=true;
        if(rt.interval_redispatch)events.back().as_object()["action"]="ACTUAL_INTERVAL_REDISPATCH";
        if(!rt.limits_respected){
            degraded=true;
            windows.back().as_object()["execution_method"]="BEST_EFFORT_LIMIT_SUPPORT";
            windows.back().as_object()["seconds_response_accepted"]=false;
            windows.back().as_object()["final_execution_feasible"]=false;
            events.back().as_object()["execution_method"]="BEST_EFFORT_LIMIT_SUPPORT";
            events.back().as_object()["action"]="BEST_EFFORT_LIMIT_SUPPORT";
            limitViolations.push_back(rt.rejection);
        }
        for(size_t e=0;e<q.elys.size();++e)mpc[e][k]=rt.power_kw[e];rtRequested[k]=delta;rtResidual[k]=rt.residual_kw;rt_us_total+=localResponseUs;rt_count++;
        // A feasible MPC reference is not enough: fallback and local feedback
        // must still respect each actuator's actual inherited operating state.
        // Validate BEFORE updating age/power, so an invalid step cannot be
        // inherited or returned as successful execution.
        for(size_t e=0;e<q.elys.size();++e){
            if(mpc[e][k]>EPS&&mpc[e][k]<q.elys[e].p_bp.front()-1e-6)return bj::object{{"status","INFEASIBLE_INTRADAY_EXECUTION"},{"engine",ENGINE_VERSION},{"reason","post-feedback actuator power is below its stable minimum"},{"replay_constraints",minimum_power_constraints(q,e,k,mpc[e][k],"intraday_post_feedback")}};
            if(!transition_ok(q.elys[e],current_p[e],mpc[e][k],age[e],q.dt))return bj::object{{"status","INFEASIBLE_INTRADAY_EXECUTION"},{"engine",ENGINE_VERSION},{"reason","post-feedback actuator violates inherited transition limits"},{"replay_constraints",transition_constraints(q,e,k,current_p[e],mpc[e][k],age[e],"intraday_post_feedback")}};
        }
        double prod=0;for(size_t e=0;e<q.elys.size();++e){bool was=current_p[e]>EPS,now=mpc[e][k]>EPS;age[e]=next_age(age[e],was,now);current_p[e]=mpc[e][k];prod+=interp_h2(q.elys[e],current_p[e]);}auto hs=h2_step(q,current_inv,prod,k);
        // Real-time feedback changes the optimizer's actuator reference. Recheck
        // its realised tank state, including the quarter-hour leakage, before
        // inheriting that state into another MPC window; never clamp away loss.
        if(!h2_inventory_in_bounds(q,hs.inventory))return bj::object{{"status","INFEASIBLE_INTRADAY_EXECUTION"},{"engine",ENGINE_VERSION},{"reason","post-feedback hydrogen inventory violates storage bounds"},{"replay_constraints",bj::object{{"passed",false},{"stage","intraday_post_feedback"},{"first_invalid_period",k},{"label",q.labels[k]},{"inventory_before_kg",current_inv},{"inventory_kg",hs.inventory},{"storage_min_kg",q.h2.smin},{"storage_max_kg",q.h2.smax},{"step_hours",q.dt},{"retention_factor",q.h2.decay},{"production_kgph",prod},{"requested_balance_kw",delta},{"residual_kw",rt.residual_kw}}}};
        if(k==95&&hs.inventory<hourly.h2.sterm-1e-6&&degraded){
            // The day-end target was traded away earlier for an unavoidable limit excess; report it.
            limitViolations.push_back(bj::object{{"passed",false},{"stage","intraday_terminal"},{"constraint","hydrogen_terminal_minimum"},{"executed_best_effort",true},{"candidate_not_executed",false},{"first_invalid_period",k},{"label",q.labels[k]},{"violations",bj::array{"hydrogen_terminal_minimum"}},{"terminal_inventory_kg",hs.inventory},{"storage_terminal_min_kg",hourly.h2.sterm}});
        }else if(k==95&&hs.inventory<hourly.h2.sterm-1e-6)return bj::object{{"status","INFEASIBLE_INTRADAY_EXECUTION"},{"engine",ENGINE_VERSION},{"reason","full-day post-feedback execution violates hydrogen terminal inventory minimum"},{"replay_constraints",bj::object{{"passed",false},{"stage","intraday_terminal"},{"first_invalid_period",k},{"label",q.labels[k]},{"terminal_inventory_kg",hs.inventory},{"storage_terminal_min_kg",hourly.h2.sterm}}}};
        std::vector<double>used(q.renewables.size());double wcap=0,pcap=0;for(const auto&rr:q.renewables){if(rr.kind=="wind")wcap+=rr.rated;else if(rr.kind=="pv")pcap+=rr.rated;}for(size_t r=0;r<used.size();++r){const auto&rr=q.renewables[r];used[r]=rr.kind=="wind"?(wcap>EPS?winda[k]*rr.rated/wcap:0.0):rr.kind=="pv"?(pcap>EPS?pva[k]*rr.rated/pcap:0.0):rr.available[k];used[r]=std::min(rr.rated,std::max(0.0,used[r]));}
        // Electrical execution must use the actual aggregate load as well as
        // actual renewable injections, not the earlier forecast boundary.
        // Reuse the existing proportional bus-load allocation model; this is
        // not an additional AC model or a claim of per-bus field telemetry.
        Scenario realised=q;double baseActualLoad=0;for(const auto&bus:q.buses)baseActualLoad+=bus.p_load;
        if(baseActualLoad<=EPS&&loada[k]>EPS)return bj::object{{"status","INFEASIBLE_INTRADAY_EXECUTION"},{"engine",ENGINE_VERSION},{"reason","actual aggregate load cannot be allocated to a zero-base-load network"},{"replay_constraints",bj::object{{"passed",false},{"stage","intraday_post_feedback"},{"constraint","linear_network"},{"model_basis","linearized_network"},{"independent_ac_validation",false},{"first_invalid_period",k},{"label",q.labels[k]},{"violations",bj::array{"actual_load_distribution_undefined"}},{"actual_load_kw",loada[k]}}}};
        if(baseActualLoad>EPS)realised.load_mult[k]=loada[k]/baseActualLoad;
        auto net=linear_network(realised,k,current_p,hs.compressor,used);
        // A best-effort interval is already listed with its excess; only an action that was
        // accepted as feasible and then fails this recheck is a controller error.
        if(!net.feasible&&rt.limits_respected){
            bj::array violations;
            if(net.grid_net>q.grid.import_limit+1e-6)violations.push_back("grid_import_limit");
            if(net.grid_net<-q.grid.export_limit-1e-6)violations.push_back("grid_export_limit");
            if(net.vmin<q.planning_vmin-2e-4)violations.push_back("voltage_lower_limit");
            if(net.vmax>q.planning_vmax+2e-4)violations.push_back("voltage_upper_limit");
            if(net.max_loading>1.0005)violations.push_back("line_loading_limit");
            return bj::object{{"status","INFEASIBLE_INTRADAY_EXECUTION"},{"engine",ENGINE_VERSION},{"reason","post-feedback execution violates configured linear-network constraints"},{"replay_constraints",bj::object{{"passed",false},{"stage","intraday_post_feedback"},{"constraint","linear_network"},{"model_basis","linearized_network"},{"independent_ac_validation",false},{"first_invalid_period",k},{"label",q.labels[k]},{"violations",violations},{"grid_net_kw",net.grid_net},{"grid_import_limit_kw",q.grid.import_limit},{"grid_export_limit_kw",q.grid.export_limit},{"minimum_voltage_pu",net.vmin},{"maximum_voltage_pu",net.vmax},{"planning_v_min_pu",q.planning_vmin},{"planning_v_max_pu",q.planning_vmax},{"maximum_line_loading_ratio",net.max_loading}}}};
        }
        executedHydrogen[k]=hs;executedNetwork[k]=net;
        current_inv=hs.inventory;inv[k]=current_inv;vmin[k]=net.vmin;vmax[k]=net.vmax;vminNonSlack[k]=net.vmin_non_slack;vmaxNonSlack[k]=net.vmax_non_slack;vminNonSlackBus[k]=net.vmin_non_slack_bus;vmaxNonSlackBus[k]=net.vmax_non_slack_bus;
        emit_progress("native_rolling_window",k+1,rollingSteps,std::string("滚动窗口校验完成 ")+q.labels[k]);
    }
    auto total_ms=std::chrono::duration<double,std::milli>(Clock::now()-st).count();double avgmpc=mpc_ms.empty()?0:std::accumulate(mpc_ms.begin(),mpc_ms.end(),0.0)/mpc_ms.size(),maxmpc=mpc_ms.empty()?0:*std::max_element(mpc_ms.begin(),mpc_ms.end());std::vector<double>alk(96,0),pem(96,0),basealk(96,0),basepem(96,0);for(size_t e=0;e<q.elys.size();++e){auto&dst=q.elys[e].kind=="PEM"?pem:alk;auto&bd=q.elys[e].kind=="PEM"?basepem:basealk;for(int k=0;k<96;++k){dst[k]+=mpc[e][k];bd[k]+=baseq[e][k];}}
    bj::array labels;for(int i=0;i<rollingSteps;++i)labels.push_back(bj::value(q.labels[i]));bj::array trig;for(int x:triggers)trig.push_back(x);
    bj::object out;
    out["status"]="OK"; out["engine"]=ENGINE_VERSION;
    out["architecture"]=usePublishedForecast
        ?"target-day forecast -> NSGA-II day-ahead plan -> scheduled quarter-hour forecast issues -> 15min MPC -> realtime local response"
        :"target-day forecast -> NSGA-II day-ahead plan -> residual update -> 15min MPC -> realtime local response";
    out["day_ahead_reused"]=true;
    out["forecast_history_source"]=forecastSource;
    out["actual_source"]=actualSource;
    out["rolling_steps"]=rollingSteps;
    if(usePublishedForecast){
        out["intraday_forecast_issues"]=issueInput->value();
        out["intraday_forecast_policy"]="16 quarter-hour forecasts issued every 2 h, with an 8-step MPC horizon";
    }
    out["actual_semantics"]=externalActual?"external 15-minute inputs are used through the current step. Missing channels use the available forecast boundary for replay and are excluded from residual updates":"scenario target-day curves are used as realised values for simulation and are not visible to the day-ahead optimizer";
    out["labels"]=labels;
    out["day_ahead_forecast"]=bj::object{{"wind_kw",to_json(dayWind)},{"pv_kw",to_json(dayPv)},{"load_kw",to_json(dayLoad)}};
    out["forecast"]=bj::object{{"wind_kw",to_json_prefix(windf,rollingSteps)},{"pv_kw",to_json_prefix(pvf,rollingSteps)},{"load_kw",to_json_prefix(loadf,rollingSteps)}};
    out["rolling_forecast"]=bj::object{{"wind_kw",to_json_prefix(rollWind,rollingSteps)},{"pv_kw",to_json_prefix(rollPv,rollingSteps)},{"load_kw",to_json_prefix(rollLoad,rollingSteps)}};
    out["actual"]=bj::object{{"wind_kw",to_json_prefix(winda,rollingSteps)},{"pv_kw",to_json_prefix(pva,rollingSteps)},{"load_kw",to_json_prefix(loada,rollingSteps)}};
    bj::object usedByAsset;for(size_t r=0;r<q.renewables.size();++r){
        std::vector<double>values(rollingSteps);for(int k=0;k<rollingSteps;++k)values[k]=executedNetwork[k].used_renew[r];
        usedByAsset[q.renewables[r].id]=to_json(values);
    }
    auto hydrogenTrace=[&](auto getter){std::vector<double>values(rollingSteps);for(int k=0;k<rollingSteps;++k)values[k]=getter(executedHydrogen[k]);return to_json(values);};
    out["execution"]=bj::object{{"renewable_used_kw_by_asset",usedByAsset},
        {"power_allocation_basis","aggregate actual wind/PV allocated by installed capacity; modeled allocation, not per-asset field measurement"},
        {"hydrogen",bj::object{
            {"production_kgph",hydrogenTrace([](const H2Step&h){return h.prod;})},
            {"charge_kgph",hydrogenTrace([](const H2Step&h){return h.charge;})},
            {"discharge_kgph",hydrogenTrace([](const H2Step&h){return h.discharge;})},
            {"direct_kgph",hydrogenTrace([](const H2Step&h){return h.direct;})},
            {"served_kgph",hydrogenTrace([](const H2Step&h){return h.served;})},
            {"shortage_kgph",hydrogenTrace([](const H2Step&h){return h.shortage;})},
            {"vent_kgph",hydrogenTrace([](const H2Step&h){return h.vent;})},
            {"compressor_kw",hydrogenTrace([](const H2Step&h){return h.compressor;})}}}};
    int redispatchCalls=0;for(const auto&w:windows)if(str(w.as_object(),"execution_method")=="ACTUAL_INTERVAL_REDISPATCH")++redispatchCalls;
    out["execution"].as_object()["interval_redispatch_calls"]=redispatchCalls;
    if(priorControls)out["execution"].as_object()["live_control_steps"]=std::move(liveControls);
    out["rolling_windows"]=windows;
    out["limits_respected"]=limitViolations.empty();out["limit_violations"]=limitViolations;
    out["schedules"]=bj::object{{"dayahead_alk_kw",to_json_prefix(basealk,rollingSteps)},{"dayahead_pem_kw",to_json_prefix(basepem,rollingSteps)},{"intraday_alk_kw",to_json_prefix(alk,rollingSteps)},{"intraday_pem_kw",to_json_prefix(pem,rollingSteps)},{"inventory_kg",to_json_prefix(inv,rollingSteps)},{"voltage_min_pu",to_json_prefix(vmin,rollingSteps)},{"voltage_max_pu",to_json_prefix(vmax,rollingSteps)},{"voltage_min_non_slack_pu",to_json_prefix(vminNonSlack,rollingSteps)},{"voltage_max_non_slack_pu",to_json_prefix(vmaxNonSlack,rollingSteps)},{"voltage_min_non_slack_bus",to_json_prefix(vminNonSlackBus,rollingSteps)},{"voltage_max_non_slack_bus",to_json_prefix(vmaxNonSlackBus,rollingSteps)},{"slack_voltage_pu",q.slack_v},{"realtime_requested_balance_kw",to_json_prefix(rtRequested,rollingSteps)},{"realtime_residual_kw",to_json_prefix(rtResidual,rollingSteps)}};
    if(usePublishedForecast)out["day_ahead_reference"]=bj::object{{"alk_kw",to_json(basealk)},{"pem_kw",to_json(basepem)}};
    // Preserve the actual post-feedback actuator state for replay. Aggregated
    // ALK/PEM curves cannot be assigned to the first device of each technology.
    bj::object intradayById,dayaheadById;
    for(size_t e=0;e<q.elys.size();++e){intradayById[q.elys[e].id]=to_json_prefix(mpc[e],rollingSteps);dayaheadById[q.elys[e].id]=to_json_prefix(baseq[e],rollingSteps);}
    out["schedules"].as_object()["intraday_electrolyzer_power_kw"]=std::move(intradayById);
    out["schedules"].as_object()["dayahead_electrolyzer_power_kw"]=std::move(dayaheadById);
    out["actuator_state_contract"]="per-asset-post-feedback-power-v1";
    out["voltage_reference"]=bj::object{{"slack_bus",q.slack},{"slack_voltage_pu",q.slack_v},{"is_fixed_reference",true},{"voltage_min_pu_and_max_pu_include_slack",true},{"operational_envelope_fields","voltage_min_non_slack_pu / voltage_max_non_slack_pu"},{"event_trigger_voltage_scope","non-slack buses only"}};
    out["triggers"]=bj::object{{"indices",trig},{"events",events},{"threshold_pct",trigger*100}};
    double maxRtResidual=0.0;for(double x:rtResidual)maxRtResidual=std::max(maxRtResidual,std::abs(x));out["performance"]=bj::object{{"dayahead_ms",da.solve_ms},{"fixed_roll_calls",(int)mpc_ms.size()},{"fixed_roll_feasible",scheduled_ok},{"fallback_calls",fallbacks},{"event_trigger_count",(int)triggers.size()},{"mpc_average_ms",avgmpc},{"mpc_max_ms",maxmpc},{"mpc_optimizer","NSGA-II"},{"mpc_population_size",mpcPop},{"mpc_generations",mpcGen},{"realtime_average_us",rt_count?rt_us_total/rt_count:0},{"realtime_response_seconds",realtime_interval_seconds},{"realtime_max_residual_kw",maxRtResidual},{"end_to_end_ms",total_ms},{"dayahead_states",da.evaluated}};
    out["performance"].as_object()["mpc_solves_this_request"]=newMpcSolves;
    out["stage_semantics"]=bj::object{{"forecast","target-day wind, PV and load boundaries come from the forecast service; future realised values are unavailable"},{"day_ahead","the 24 h / 1 h plan is supplied by the completed day-ahead optimization and reused unchanged as the MPC baseline"},{"intraday",usePublishedForecast?"MPC uses only forecasts issued as of each 15 min step; gaps use the day-ahead numerical boundary":"at each 15 min step, only available prior observations update residual bias before the moving horizon is optimized"},{"event_trigger","the prior forecast error on available data or voltage deviation above the threshold widens the immediate MPC search"},{"realtime","PEM-priority local balancing uses available current data and obeys configured ramp rates and stable power ranges; any unabsorbed mismatch is returned explicitly"}};
    return out;
}
static bj::object fixed_evaluate_json(const bj::object&req){
    Scenario raw=parse_scenario(obj(req,"scenario"));Scenario s=raw;
    std::vector<double>fw,fp,fl;std::string forecastSource;
    if(extract_forecast_arrays(req,raw.periods,fw,fp,fl,forecastSource))s=apply_power_forecast(raw,fw,fp,fl);
    const auto&schedule=obj(req,"fixed_electrolyzer_power_kw");DispatchResult d;d.feasible=true;
    d.ely_power.assign(s.elys.size(),std::vector<double>(s.periods,0));d.h2.resize(s.periods);d.lin.resize(s.periods);
    double inv=s.h2.sinit;std::vector<double>prev(s.elys.size());std::vector<int>scheduleAge(s.elys.size());
    for(size_t e=0;e<s.elys.size();++e){
        prev[e]=s.elys[e].initial_power;
        scheduleAge[e]=s.elys[e].initial_on?std::max(1,s.elys[e].initial_duration):-std::max(1,s.elys[e].initial_duration);
        auto it=schedule.find(s.elys[e].id);
        if(it==schedule.end()||!it->value().is_array())throw std::runtime_error("fixed schedule missing electrolyzer "+s.elys[e].id);
        auto vals=nums(it->value().as_array());
        if((int)vals.size()!=s.periods)throw std::runtime_error("fixed schedule length mismatch for "+s.elys[e].id);
        for(int t=0;t<s.periods;++t){
            if(!std::isfinite(vals[t])||vals[t]<-1e-7||vals[t]>s.elys[e].p_bp.back()+1e-7)throw std::runtime_error("fixed schedule contains out-of-range power for "+s.elys[e].id);
            if(vals[t]>EPS&&vals[t]<s.elys[e].p_bp.front()-1e-6)return bj::object{{"status","INFEASIBLE"},{"engine",ENGINE_VERSION},{"reason","fixed schedule violates electrolyzer minimum stable power"},{"replay_constraints",minimum_power_constraints(s,e,t,vals[t],"fixed_schedule_replay")}};
            d.ely_power[e][t]=std::max(0.0,vals[t]);
        }
    }
    auto st=Clock::now();
    for(int t=0;t<s.periods;++t){
        double prod=0;std::vector<double>power(s.elys.size());
        for(size_t e=0;e<s.elys.size();++e){
            power[e]=d.ely_power[e][t];
            if(!transition_ok(s.elys[e],prev[e],power[e],scheduleAge[e],s.dt))return bj::object{{"status","INFEASIBLE"},{"engine",ENGINE_VERSION},{"reason","fixed schedule violates electrolyzer transition limits"},{"replay_constraints",transition_constraints(s,e,t,prev[e],power[e],scheduleAge[e],"fixed_schedule_replay")}};
            prod+=interp_h2(s.elys[e],power[e]);
        }
        d.h2[t]=h2_step(s,inv,prod,t);inv=d.h2[t].inventory;
        if(!h2_inventory_in_bounds(s,inv))return bj::object{{"status","INFEASIBLE"},{"engine",ENGINE_VERSION},{"reason","fixed schedule violates hydrogen inventory bounds after leakage"},{"replay_constraints",bj::object{{"passed",false},{"first_invalid_period",t},{"inventory_kg",inv},{"storage_min_kg",s.h2.smin},{"storage_max_kg",s.h2.smax}}}};
        std::vector<double>used(s.renewables.size());for(size_t r=0;r<used.size();++r)used[r]=s.renewables[r].available[t];
        d.lin[t]=linear_network(s,t,power,d.h2[t].compressor,used);
        double avail=0,use=0;for(size_t r=0;r<used.size();++r){avail+=s.renewables[r].available[t];use+=d.lin[t].used_renew[r];}
        d.curt+=(avail-use)*s.dt;d.vdev+=d.lin[t].voltage_dev;d.cost+=step_operating_cost(s,t,prev,power,d.h2[t],d.lin[t]);
        for(size_t e=0;e<s.elys.size();++e){scheduleAge[e]=next_age(scheduleAge[e],prev[e]>EPS,power[e]>EPS);prev[e]=power[e];}
    }
    if(inv<s.h2.sterm-1e-6)return bj::object{{"status","INFEASIBLE"},{"engine",ENGINE_VERSION},{"reason","fixed schedule violates hydrogen terminal inventory minimum"},{"replay_constraints",bj::object{{"passed",false},{"terminal_inventory_kg",inv},{"storage_terminal_min_kg",s.h2.sterm}}}};
    d.solve_ms=std::chrono::duration<double,std::milli>(Clock::now()-st).count();auto out=result_json(s,d,false);out["computation_audit"].as_object()["fixed_schedule_replay"]=true;out["computation_audit"].as_object()["online_optimization_performed"]=false;return out;
}

static bj::object battery_benchmark_json(const bj::object& req){
    Scenario s=parse_scenario(obj(req,"scenario"));
    bj::object options; if(auto it=req.find("options");it!=req.end()&&it->value().is_object()) options=it->value().as_object();
    double defaultPower=0.0; for(const auto& e:s.elys) if(!e.p_bp.empty()) defaultPower+=e.p_bp.back();
    const double P=std::max(1.0,num(options,"battery_power_kw",defaultPower>0?defaultPower:1000.0));
    const double E=std::max(P,num(options,"battery_energy_kwh",4.0*P));
    const double eta_rt=clampd(num(options,"roundtrip_efficiency",0.90),0.5,0.999);
    const double eta=std::sqrt(eta_rt), initial=clampd(num(options,"initial_soc",0.50),0.05,0.95)*E;
    // The default hourly retention corresponds to 0.30% passive loss per day.
    // Both self-discharge and throughput degradation are explicit planning
    // assumptions and are returned in the audit payload; neither is hidden in
    // the grid energy price.
    const double defaultSelfLoss=1.0-std::pow(1.0-0.003,1.0/24.0);
    const double selfLoss=clampd(num(options,"self_discharge_fraction_per_hour",defaultSelfLoss),0.0,0.02);
    const double degradationCost=std::max(0.0,num(options,"degradation_cost_yuan_per_kwh_throughput",0.08));
    const double terminalTolerance=clampd(num(options,"terminal_soc_tolerance_fraction",0.01),0.0,0.05);
    const int bus=integer(options,"battery_bus",s.h2.bus?s.h2.bus:s.slack);
    const int NS=81, NA=13, T=s.periods; const double stepE=E/(NS-1);
    std::vector<double> load(T,0), ravail(T,0); for(int t=0;t<T;++t){for(const auto&b:s.buses)load[t]+=b.p_load*s.load_mult[t];for(const auto&r:s.renewables)ravail[t]+=r.available[t];}
    // A bin stores the continuous SOC of the cheapest path assigned to it.
    // Keeping that continuous value (instead of replacing it by the bin centre)
    // prevents the state discretisation from silently creating or destroying
    // energy at every transition.
    struct Cell{double cost{INF};int prev{-1};double action{0};double continuous_soc{0};};
    std::vector<std::vector<Cell>> dp(T+1,std::vector<Cell>(NS));
    int initIdx=std::max(0,std::min(NS-1,(int)std::llround(initial/stepE))); dp[0][initIdx].cost=0;dp[0][initIdx].continuous_soc=initial;
    for(int t=0;t<T;++t){
        for(int si=0;si<NS;++si){ if(dp[t][si].cost>=INF/2) continue; double soc=dp[t][si].continuous_soc;
            for(int ai=0;ai<NA;++ai){ double b=-P + 2.0*P*ai/(NA-1); // + discharge, - charge
                double retained=soc*std::pow(1.0-selfLoss,s.dt);
                double nsoc=retained + (b<0?(-b)*eta*s.dt:-(b/eta)*s.dt); if(nsoc<-1e-7||nsoc>E+1e-7)continue;
                double net=load[t]-ravail[t]-b; double imp=std::max(0.0,net); if(imp>s.grid.import_limit+1e-7)continue;
                double surplus=std::max(0.0,-net); double exp=std::min(surplus,s.grid.export_limit); double curt=std::max(0.0,surplus-exp);
                double c=(imp*s.grid.buy[t]-exp*s.grid.sell[t]+curt*s.curtail_penalty+(0.015+degradationCost)*std::abs(b))*s.dt;
                int ni=std::max(0,std::min(NS-1,(int)std::llround(nsoc/stepE))); if(dp[t][si].cost+c<dp[t+1][ni].cost){dp[t+1][ni]={dp[t][si].cost+c,si,b,nsoc};}
            }
        }
    }
    int best=-1;double bestCost=INF;double terminalFloor=std::max(0.0,initial*std::pow(1.0-selfLoss,T*s.dt)-terminalTolerance*E);
    for(int si=0;si<NS;++si){double soc=dp[T][si].continuous_soc;if(dp[T][si].cost>=INF/2||soc+1e-7<terminalFloor)continue;if(dp[T][si].cost<bestCost){bestCost=dp[T][si].cost;best=si;}}
    if(best<0)return bj::object{{"status","INFEASIBLE"},{"engine",ENGINE_VERSION},{"benchmark","battery_storage"}};
    std::vector<double> bat(T),soc(T),charge(T),discharge(T),gridin(T),gridout(T),rcurt(T),rused(T),vmin(T),vmax(T),acgrid(T),loss(T);std::vector<std::optional<double>>vminNonSlack(T),vmaxNonSlack(T);std::vector<std::optional<int>>vminBus(T),vmaxBus(T),vminNonSlackBus(T),vmaxNonSlackBus(T);int cur=best;
    for(int t=T-1;t>=0;--t){bat[t]=dp[t+1][cur].action;cur=dp[t+1][cur].prev;}
    double state=initial,selfDischargeEnergy=0.0,throughputEnergy=0.0;for(int t=0;t<T;++t){double retained=state*std::pow(1.0-selfLoss,s.dt);selfDischargeEnergy+=std::max(0.0,state-retained);state=retained;if(bat[t]>=0){discharge[t]=bat[t];state-=bat[t]/eta*s.dt;}else{charge[t]=-bat[t];state+=(-bat[t])*eta*s.dt;}throughputEnergy+=std::abs(bat[t])*s.dt;state=clampd(state,0,E);soc[t]=state;double net=load[t]-ravail[t]-bat[t];gridin[t]=std::max(0.0,net);double surplus=std::max(0.0,-net);gridout[t]=std::min(surplus,s.grid.export_limit);rcurt[t]=std::max(0.0,surplus-gridout[t]);rused[t]=std::max(0.0,ravail[t]-rcurt[t]);}
    Scenario bs=s;bs.elys.clear();Renewable br;br.id="BAT-DIS";br.kind="battery";br.bus=bus;br.rated=P;br.available=discharge;br.om=0;bs.renewables.push_back(br);Electrolyzer bc;bc.id="BAT-CH";bc.kind="BATTERY";bc.bus=bus;bc.p_bp={P};bc.h_bp={0};bc.ru=bc.rd=1e9;bc.startup_ramp=bc.shutdown_ramp=P;bs.elys.push_back(bc);
    const int nb=bs.buses.size(),nl=bs.branches.size();std::vector<std::vector<double>>vmap(nb,std::vector<double>(T)),lmap(nl,std::vector<double>(T));bool acpass=true;double acvmin=2,acvmax=0,maxload=0,totloss=0,maxres=0;std::optional<double>acvminNonSlack,acvmaxNonSlack;std::optional<int>acvminNonSlackBus,acvmaxNonSlackBus;
    for(int t=0;t<T;++t){std::vector<double> used(bs.renewables.size(),0);double realAvail=ravail[t];double ratio=realAvail>EPS?rused[t]/realAvail:0;for(size_t r=0;r<s.renewables.size();++r)used[r]=s.renewables[r].available[t]*ratio;used.back()=discharge[t];auto ac=ac_bfs_period(bs,t,std::vector<double>{charge[t]},0.0,used);acpass=acpass&&ac.passed;vmin[t]=ac.vmin;vmax[t]=ac.vmax;vminNonSlack[t]=ac.vmin_non_slack;vmaxNonSlack[t]=ac.vmax_non_slack;vminBus[t]=ac.vmin_bus;vmaxBus[t]=ac.vmax_bus;vminNonSlackBus[t]=ac.vmin_non_slack_bus;vmaxNonSlackBus[t]=ac.vmax_non_slack_bus;if(ac.vmin_non_slack&&(!acvminNonSlack||*ac.vmin_non_slack<*acvminNonSlack)){acvminNonSlack=ac.vmin_non_slack;acvminNonSlackBus=ac.vmin_non_slack_bus;}if(ac.vmax_non_slack&&(!acvmaxNonSlack||*ac.vmax_non_slack>*acvmaxNonSlack)){acvmaxNonSlack=ac.vmax_non_slack;acvmaxNonSlackBus=ac.vmax_non_slack_bus;}acgrid[t]=ac.grid_p_kw;loss[t]=ac.loss_kw;totloss+=loss[t]*s.dt;acvmin=std::min(acvmin,ac.vmin);acvmax=std::max(acvmax,ac.vmax);maxload=std::max(maxload,ac.maxload);maxres=std::max(maxres,ac.residual);for(int b=0;b<nb;++b)vmap[b][t]=ac.v[b];for(int l=0;l<nl;++l)lmap[l][t]=ac.loading[l];}
    bj::object volts,loads;for(int b=0;b<nb;++b)volts[std::to_string(bs.buses[b].id)]=to_json(vmap[b]);for(int l=0;l<nl;++l)loads[bs.branches[l].id]=to_json(lmap[l]);
    double avE=std::accumulate(ravail.begin(),ravail.end(),0.0)*s.dt,useE=std::accumulate(rused.begin(),rused.end(),0.0)*s.dt,impE=std::accumulate(gridin.begin(),gridin.end(),0.0)*s.dt,expE=std::accumulate(gridout.begin(),gridout.end(),0.0)*s.dt,curE=std::accumulate(rcurt.begin(),rcurt.end(),0.0)*s.dt;
    double totalLoadE=std::accumulate(load.begin(),load.end(),0.0)*s.dt;bj::value renewableUtilization=avE>EPS?bj::value(100.0*useE/avE):bj::value(nullptr);double nativeSurplusHours=0;for(int t=0;t<T;++t)if(ravail[t]>load[t]+1e-6)nativeSurplusHours+=s.dt;bj::object metrics{{"objective_yuan",bestCost},{"dispatch_cost_yuan",bestCost},{"total_load_kwh",totalLoadE},{"renewable_available_kwh",avE},{"renewable_used_kwh",useE},{"renewable_utilization_pct",renewableUtilization},{"renewable_local_absorption_kwh",nullptr},{"renewable_local_absorption_pct",nullptr},{"renewable_local_absorption_accounting","N/A: battery SOC source attribution is not modeled, so discharge export cannot be assigned to renewable or grid charging without a provenance state"},{"renewable_to_native_load_ratio_pct",totalLoadE>EPS?100.0*avE/totalLoadE:0.0},{"native_renewable_surplus_hours",nativeSurplusHours},{"curtailment_kwh",curE},{"grid_import_kwh",impE},{"grid_export_kwh",expE},{"hydrogen_production_kg",0.0},{"hydrogen_served_kg",0.0},{"hydrogen_shortage_kg",0.0},{"battery_self_discharge_kwh",selfDischargeEnergy},{"battery_throughput_kwh",throughputEnergy},{"battery_degradation_cost_yuan",degradationCost*throughputEnergy},{"ac_voltage_min_pu",acvmin},{"ac_voltage_max_pu",acvmax},{"ac_voltage_min_non_slack_pu",nullable(acvminNonSlack)},{"ac_voltage_max_non_slack_pu",nullable(acvmaxNonSlack)},{"ac_slack_voltage_pu",s.slack_v},{"ac_slack_bus",s.slack},{"ac_voltage_qualification_pct",acpass?100.0:0.0},{"ac_max_line_loading_pct",maxload*100.0},{"ac_total_loss_kwh",totloss}};
    bj::object h{{"production_kgph",to_json(std::vector<double>(T,0.0))},{"direct_kgph",to_json(std::vector<double>(T,0.0))},{"demand_kgph",to_json(std::vector<double>(T,0.0))},{"served_kgph",to_json(std::vector<double>(T,0.0))},{"shortage_kgph",to_json(std::vector<double>(T,0.0))},{"inventory_kg",to_json(std::vector<double>(T,0.0))},{"charge_kgph",to_json(std::vector<double>(T,0.0))},{"discharge_kgph",to_json(std::vector<double>(T,0.0))},{"vent_kgph",to_json(std::vector<double>(T,0.0))}};
    bj::object out{{"status",acpass?"AC_FEASIBLE_NATIVE":"VALIDATION_FAILED"},{"model_version",ENGINE_VERSION},{"result_data_contract_version","3.2-native-cpp-v1"},{"labels",[&](){bj::array a;for(auto&x:s.labels)a.push_back(bj::value(x));return a;}()},{"metrics",metrics},{"series",bj::object{{"load_kw",to_json(load)},{"renewable_available_kw",to_json(ravail)},{"renewable_used_kw",to_json(rused)},{"renewable_curtailed_kw",to_json(rcurt)},{"grid_import_kw",to_json(gridin)},{"grid_export_kw",to_json(gridout)},{"electrolyzer_power_kw",to_json(std::vector<double>(T,0.0))},{"ac_voltage_min_pu",to_json(vmin)},{"ac_voltage_max_pu",to_json(vmax)},{"ac_voltage_min_bus",to_json(vminBus)},{"ac_voltage_max_bus",to_json(vmaxBus)},{"ac_voltage_min_non_slack_pu",to_json(vminNonSlack)},{"ac_voltage_max_non_slack_pu",to_json(vmaxNonSlack)},{"ac_voltage_min_non_slack_bus",to_json(vminNonSlackBus)},{"ac_voltage_max_non_slack_bus",to_json(vmaxNonSlackBus)},{"ac_grid_net_kw",to_json(acgrid)}}},{"hydrogen",h},{"battery",bj::object{{"power_rating_kw",P},{"energy_rating_kwh",E},{"roundtrip_efficiency",eta_rt},{"self_discharge_fraction_per_hour",selfLoss},{"self_discharge_pct_per_day",100.0*(1.0-std::pow(1.0-selfLoss,24.0))},{"degradation_cost_yuan_per_kwh_throughput",degradationCost},{"terminal_soc_floor_kwh",terminalFloor},{"self_discharge_kwh",selfDischargeEnergy},{"throughput_kwh",throughputEnergy},{"bus",bus},{"charge_kw",to_json(charge)},{"discharge_kw",to_json(discharge)},{"soc_kwh",to_json(soc)}}},{"network",bj::object{{"ac_voltage_by_bus_pu",volts},{"ac_line_loading_by_line_ratio",loads},{"voltage_reference",bj::object{{"slack_bus",s.slack},{"slack_voltage_pu",s.slack_v},{"is_fixed_reference",true},{"overall_extrema_include_slack",true},{"preferred_operational_envelope","non-slack extrema"}}}}},{"ac_validation",bj::object{{"passed",acpass},{"min_voltage_pu",acvmin},{"max_voltage_pu",acvmax},{"min_non_slack_voltage_pu",nullable(acvminNonSlack)},{"max_non_slack_voltage_pu",nullable(acvmaxNonSlack)},{"min_non_slack_voltage_bus",nullable(acvminNonSlackBus)},{"max_non_slack_voltage_bus",nullable(acvmaxNonSlackBus)},{"slack_bus",s.slack},{"slack_voltage_pu",s.slack_v},{"slack_is_fixed_reference",true},{"overall_extrema_include_slack",true},{"max_line_loading_ratio",maxload},{"voltage_by_bus_pu",volts},{"line_loading_by_line_ratio",loads},{"max_fixed_point_residual",maxres}}},{"solver",bj::object{{"name","Native C++ battery SOC dynamic program"},{"version",ENGINE_VERSION},{"termination_condition","bucketed_dynamic_programming_optimum_over_discrete_power_actions"},{"state_semantics","continuous SOC is conserved inside each winning SOC bin"},{"total_seconds",0.0},{"model_size",bj::object{{"soc_state_bins",NS},{"power_actions",NA}}}}},{"cost_breakdown",bj::object{{"total",bestCost},{"battery_degradation",degradationCost*throughputEnergy}}},{"computation_audit",bj::object{{"engine","native_cpp"},{"operational_optimizer","battery SOC dynamic programming benchmark"},{"battery_self_discharge_explicit",true},{"battery_throughput_degradation_explicit",true},{"continuous_soc_energy_conservation",true},{"front_end_synthetic_results",false},{"ac_validation_independent",true},{"exact_milp_certificate",false}}}};
    return out;
}

static bj::object realtime_json(const bj::object&req){
    Scenario s=parse_scenario(obj(req,"scenario"));const auto&state=obj(req,"state");double delta=num(req,"disturbance_kw",0);double interval=num(req,"response_interval_seconds",1.0);std::vector<double>p(s.elys.size(),0);
    if(auto it=state.find("electrolyzer_power_kw");it!=state.end()&&it->value().is_object()){const auto&m=it->value().as_object();for(size_t e=0;e<s.elys.size();++e){auto jt=m.find(s.elys[e].id);if(jt!=m.end()){if(jt->value().is_double())p[e]=jt->value().as_double();else if(jt->value().is_int64())p[e]=(double)jt->value().as_int64();}}}
    for(size_t e=0;e<s.elys.size();++e){
        if(!std::isfinite(p[e])||p[e]<-1e-7||p[e]>s.elys[e].p_bp.back()+1e-6)return bj::object{{"status","INFEASIBLE_REALTIME_STATE"},{"engine",ENGINE_VERSION},{"reason","input actuator state exceeds configured bounds"},{"device",s.elys[e].id},{"power_kw",p[e]}};
        if(p[e]>EPS&&p[e]<s.elys[e].p_bp.front()-1e-6)return bj::object{{"status","INFEASIBLE_REALTIME_STATE"},{"engine",ENGINE_VERSION},{"reason","input actuator state is below the stable minimum; state is not clipped"},{"device",s.elys[e].id},{"power_kw",p[e]},{"minimum_stable_power_kw",s.elys[e].p_bp.front()}};
    }
    auto t0=Clock::now();auto rt=apply_realtime_balance(s,p,delta,interval);bj::array acts;for(size_t e=0;e<s.elys.size();++e)acts.push_back(bj::object{{"device",s.elys[e].id},{"kind",s.elys[e].kind},{"from_kw",p[e]},{"to_kw",rt.power_kw[e]},{"delta_kw",rt.delta_kw[e]}});double us=std::chrono::duration<double,std::micro>(Clock::now()-t0).count();
    return bj::object{{"status","OK"},{"engine",ENGINE_VERSION},{"requested_balance_kw",delta},{"residual_kw",rt.residual_kw},{"actions",acts},{"response_us",us},{"response_interval_seconds",interval},{"priority","PEM first, ALK second"},{"model_semantics","PEM-priority control-reference allocation; all devices obey configured ramp rates and stable power ranges; no electrochemical transient or standalone start/stop-duration simulation"}};
}

static bj::object dispatch(const bj::object&req){
    std::string cmd=str(req,"command");
    if(cmd=="health")return bj::object{{"ok",true},{"engine",ENGINE_VERSION},{"language","C++20"},
        {"allocated_cpu_threads",allocated_cpu_threads()},{"default_compute_threads",std::min(8u,allocated_cpu_threads())},
        {"features",bj::array{"external_pytorch_lstm_forecast","forecast_driven_day_ahead","confirmed_dayahead_plan_reuse","nsga2_pareto","nsga2_intraday_mpc","rolling_observation_masks","intraday_forecast_issues","intraday_forecast_4h","fixed_15min_mpc","external_15min_actual_series","partial_live_replay","event_trigger","realtime_response","state_inheritance","fixed_schedule_replay","battery_soc_dp_benchmark","equal_cost_renewable_benchmark","response_benchmark","ac_bfs","parallel_seed_search","parallel_population_evaluation","exact_period_network_cache","native_wall_time_limit"}}};
    configure_compute(req);
    bj::object out;
    try{
        if(cmd=="optimize")out=run_optimize(req);
        else if(cmd=="multiscale")out=multiscale_json(req);
        else if(cmd=="evaluate_fixed")out=fixed_evaluate_json(req);
        else if(cmd=="battery_benchmark")out=battery_benchmark_json(req);
        else if(cmd=="response_benchmark")out=response_benchmark_json(req);
        else if(cmd=="realtime")out=realtime_json(req);
        else return bj::object{{"status","ERROR"},{"error",cmd=="forecast"?"native legacy forecast command disabled; use the PyTorch LSTM forecast service before day-ahead optimization":"unknown command"}};
    }catch(const ComputeBudgetExceeded&){
        out=bj::object{{"status","TIME_LIMIT_NO_COMPLETED_PLAN"},{"engine",ENGINE_VERSION},
            {"infeasibility_proven",false},{"time_limit_s",compute_budget_seconds}};
    }
    if(!out.contains("computation_audit")||!out["computation_audit"].is_object())out["computation_audit"]=bj::object{};
    auto&a=out["computation_audit"].as_object();
    a["parallel_threads"]=compute_threads;a["allocated_cpu_threads"]=allocated_cpu_threads();
    a["network_cache_hits"]=network_cache_hits.load();a["network_cache_misses"]=network_cache_misses.load();
    a["native_wall_time_limit_supported"]=true;a["time_limit_s"]=compute_budget_seconds>0?bj::value(compute_budget_seconds):bj::value(nullptr);
    a["request_elapsed_seconds"]=std::chrono::duration<double>(Clock::now()-compute_started).count();
    return out;
}
int main(int argc,char**argv){std::ios::sync_with_stdio(false);std::cin.tie(nullptr);std::string line;if(argc>1&&std::string(argv[1])=="--self-test"){bj::object r{{"command","health"}};std::cout<<bj::serialize(dispatch(r))<<"\n";return 0;}while(std::getline(std::cin,line)){if(line.empty())continue;try{auto v=bj::parse(line);if(!v.is_object())throw std::runtime_error("request must be object");active_progress_id=str(v.as_object(),"progress_id","");auto response=dispatch(v.as_object());active_progress_id.clear();std::cout<<bj::serialize(response)<<"\n"<<std::flush;}catch(const std::exception&e){active_progress_id.clear();std::cout<<bj::serialize(bj::object{{"status","ERROR"},{"error",e.what()}})<<"\n"<<std::flush;}}return 0;}
