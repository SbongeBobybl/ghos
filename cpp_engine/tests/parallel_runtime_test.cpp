#define main engine_console_main
#include "../src/main.cpp"
#undef main

static void require(bool condition,const char* message){if(!condition)throw std::runtime_error(message);}
int main(){
    try{
        configure_compute(bj::object{{"options",bj::object{{"parallel_threads",4}}}});
        std::array<std::atomic<int>,128>counts{};
        for(int pass=0;pass<16;++pass)parallel_for(counts.size(),[&](size_t i){++counts[i];});
        for(auto&n:counts)require(n==16,"lost or duplicate worker task");
        bool caught=false;
        try{parallel_for(128,[](size_t i){if(i==3)throw std::runtime_error("injected worker failure");});}
        catch(const std::runtime_error&){caught=true;}
        require(caught,"worker exception was swallowed");
        parallel_for(128,[&](size_t i){++counts[i];});
        for(auto&n:counts)require(n==17,"pool failed to recover");

        Scenario s;s.periods=2;s.dt=1;s.sbase_kva=1000;s.vbase_kv=12.66;s.zbase=160.2756;s.slack=1;s.slack_v=1;
        Bus b;b.id=1;b.p_load=10;b.q_load=3;s.buses={b};s.bus_index[1]=0;s.topology_desc={0};s.topology_asc={0};
        s.load_mult={1,2};s.h2.bus=1;s.grid.import_limit=1000;s.grid.export_limit=1000;s.grid.q_limit=1000;
        Electrolyzer e;e.bus=1;s.elys={e};Renewable r;r.bus=1;r.rated=5;r.available={4,5};s.renewables={r};
        NetworkMemo memo(s,0);
        std::vector<double>p{2},available{4};
        auto a=memo.get(p,0,available),again=memo.get(p,0,available);
        auto raw=linear_network(s,0,p,0,available);
        require(a==again,"identical exact key did not hit cache");
        require(a->grid_net==raw.grid_net&&a->voltages==raw.voltages&&a->used_renew==raw.used_renew,"memo changed network result");
        auto compressor=memo.get(p,1,available);
        require(compressor!=a&&compressor->grid_net==a->grid_net+1,"compressor load missing from key");
        auto near=memo.get({std::nextafter(2.0,3.0)},0,available);
        require(near!=a,"network power key was rounded");
        NetworkMemo next_period(s,1);auto next=next_period.get(p,0,{5});
        require(next->grid_net==linear_network(s,1,p,0,{5}).grid_net&&next->grid_net!=a->grid_net,"period cache contamination");
        Scenario changed=s;changed.buses[0].p_load=30;NetworkMemo new_scenario(changed,0);
        require(new_scenario.get(p,0,available)->grid_net!=a->grid_net,"scenario cache contamination");
        parallel_for(128,[&](size_t){require(memo.get(p,0,available)->grid_net==raw.grid_net,"parallel cache corruption");});

        Scenario control=s;control.dt=.25;control.buses[0].p_load=20;control.renewables[0].available={0,0};
        control.grid.import_limit=142;control.h2.smin=0;control.h2.smax=300;control.h2.decay=1;
        control.h2.chmax=100;control.h2.dismax=100;control.h2.demand={0,0};
        Electrolyzer pem;pem.id="PEM-33";pem.kind="PEM";pem.bus=1;pem.p_bp={36,360};pem.h_bp={.01,.1};
        pem.ru=pem.rd=360;pem.startup_ramp=pem.shutdown_ramp=360;pem.min_up=pem.min_down=4;pem.initial_power=198;
        Electrolyzer aux=pem;aux.id="AUX";aux.kind="ALK";aux.p_bp={1,20};aux.h_bp={.01,.1};aux.ru=aux.rd=40;
        aux.startup_ramp=aux.shutdown_ramp=20;aux.initial_power=20;control.elys={pem,aux};
        control.labels={"17:15","17:30"};
        bool feasible=false,filtered=false;
        auto rejected=safe_realtime_balance(control,0,55,{198,20},{29,29},{108,20},-10,60,0,feasible,filtered);
        require(!feasible,"counterexample did not reject its seconds response");
        require(rejected.power_kw==std::vector<double>({198,20}),"rejected wanted command escaped safety filter");
        auto recovered=safe_realtime_balance(control,0,55,{198,20},{29,29},{108,20},-10,60,0,feasible,filtered,true);
        require(feasible&&recovered.interval_redispatch,"legal interval redispatch was not found");
        require(transition_ok(pem,198,recovered.power_kw[0],29,.25),"recovered PEM exceeds quarter-hour ramp");
        require(linear_network(control,0,recovered.power_kw,0,{0}).feasible,"redispatch bypassed actual network");
        require(recovered.power_kw[0]>=108-1e-6,"96 kW illegal drop was retained");
        auto inherited=power_levels(pem);
        require(std::find(inherited.begin(),inherited.end(),198)!=inherited.end(),"continuous inherited hold state missing");
        State younger,older;younger.prev_power=older.prev_power={198};younger.age={8};older.age={9};
        pem.min_up=16;
        require(state_key(younger,{inherited},{pem})!=state_key(older,{inherited},{pem}),"unmatured commitment ages merged");
        younger.age={16};older.age={20};
        require(state_key(younger,{inherited},{pem})==state_key(older,{inherited},{pem}),"matured equivalent ages not merged");

        configure_compute(bj::object{{"options",bj::object{{"parallel_threads",4},{"time_limit_s",0.001}}}});
        caught=false;
        try{parallel_for(128,[](size_t){std::this_thread::sleep_for(std::chrono::milliseconds(2));check_compute_budget();});}
        catch(const ComputeBudgetExceeded&){caught=true;}
        require(caught,"parallel deadline was not propagated");
        configure_compute(bj::object{{"options",bj::object{{"parallel_threads",4}}}});
        parallel_for(128,[](size_t){});
        std::cout<<"PARALLEL_RUNTIME_AND_EXACT_CACHE_PASS\n";
        return 0;
    }catch(const std::exception&e){std::cerr<<e.what()<<"\n";return 1;}
}
