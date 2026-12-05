#pragma once
// Rejected fast responses never become commands. An explicit interval
// redispatch uses the 15-minute inherited ramp budget, not a seconds response.
//
// Limits fall into two groups. Actuator limits (stable minimum, ramps, start/stop durations)
// and the physical tank bounds are hard: no command ever leaves them. Network limits and the
// day-end reachability reserve describe the resulting state, which also depends on the actual
// load and renewable output. When no admissible action can meet them, the redispatch executes
// the least-violating admissible action and reports the excess; it is never marked feasible.

// How far an operating point lies outside the configured linear-network limits, as one
// comparable number: voltage excess in p.u., plus line-loading and grid-exchange excess scaled
// to the same order. Zero means every limit is met (same tolerances as NetworkEval::feasible).
static double network_limit_excess(const Scenario&s,const NetworkEval&n){
    double e=std::max(0.0,(s.planning_vmin-2e-4)-n.vmin)+std::max(0.0,n.vmax-(s.planning_vmax+2e-4));
    e+=0.05*std::max(0.0,n.max_loading-1.0005);
    e+=0.05*std::max(0.0,n.grid_net-s.grid.import_limit-1e-6)/std::max(1.0,s.grid.import_limit);
    e+=0.05*std::max(0.0,-s.grid.export_limit-1e-6-n.grid_net)/std::max(1.0,s.grid.export_limit);
    return e;
}
static RealtimeBalanceResult safe_realtime_balance(
    const Scenario&s,int t,double inventory,const std::vector<double>&previous,
    const std::vector<int>&age,const std::vector<double>&reference,double requested,
    double seconds,double reserveAfter,bool&feasible,bool&filtered,bool intervalRedispatch=false
){
    auto wanted=apply_realtime_balance(s,reference,requested,seconds);
    RealtimeBalanceResult best;best.power_kw=previous;best.delta_kw.assign(previous.size(),0);
    best.residual_kw=requested;best.interval_redispatch=intervalRedispatch;feasible=false;filtered=false;
    std::vector<std::vector<double>>levels(s.elys.size());
    for(size_t e=0;e<s.elys.size();++e){
        const auto&dev=s.elys[e];
        double lo=intervalRedispatch?0.0:std::max(0.0,reference[e]-dev.rd*seconds/3600.0);
        double hi=intervalRedispatch?dev.p_bp.back():std::min(dev.p_bp.back(),reference[e]+dev.ru*seconds/3600.0);
        double onLo=dev.p_bp.front(),onHi=dev.p_bp.back();
        if(previous[e]>EPS){onLo=std::max(onLo,previous[e]-dev.rd*s.dt);onHi=std::min(onHi,previous[e]+dev.ru*s.dt);}
        else onHi=std::min(onHi,dev.startup_ramp);
        double legalLo=std::max(lo,onLo),legalHi=std::min(hi,onHi);
        std::vector<double>choices{reference[e],wanted.power_kw[e],previous[e],legalLo,legalHi,0.0,dev.p_bp.front()};
        if(intervalRedispatch){
            auto discrete=power_levels(dev);choices.insert(choices.end(),discrete.begin(),discrete.end());
            // Generate an additional admissible optimization candidate; never
            // clip a user input or an already-issued instruction.
            if(legalLo<=legalHi)choices.push_back(clampd(wanted.power_kw[e],legalLo,legalHi));
        }
        for(double p:choices){
            if(p<lo-1e-6||p>hi+1e-6||p<0.0||p>dev.p_bp.back()+1e-6||(p>EPS&&p<dev.p_bp.front()-1e-6))continue;
            if(!transition_ok(dev,previous[e],p,age[e],s.dt))continue;
            if(!intervalRedispatch){
                if(reference[e]<=EPS&&p>dev.startup_ramp+1e-6)continue;
                if(reference[e]>EPS&&p<=EPS&&reference[e]>dev.shutdown_ramp+1e-6)continue;
            }
            levels[e].push_back(p);
        }
        std::sort(levels[e].begin(),levels[e].end());
        levels[e].erase(std::unique(levels[e].begin(),levels[e].end()),levels[e].end());
        if(levels[e].empty()){
            best.rejection=bj::object{{"passed",false},{"stage","intraday_post_feedback"},{"constraint","joint_interval_feasibility"},
                {"candidate_not_executed",true},{"device",dev.id},{"first_invalid_period",t},{"label",s.labels[t]},
                {"reason","no admissible device power in the response box"}};
            return best;
        }
    }
    std::vector<double>available(s.renewables.size());for(size_t r=0;r<available.size();++r)available[r]=s.renewables[r].available[t];
    NetworkMemo memo(s,t);std::mutex mutex;double bestResidual=INF,bestDistance=INF,rejectedDistance=INF;
    size_t bestOrder=std::numeric_limits<size_t>::max(),rejectedOrder=bestOrder;
    std::vector<double>rejected;H2Step rejectedHydrogen;NetworkEval rejectedNetwork;
    bool haveEffort=false;double effortExcess=INF,effortShort=INF,effortResidual=INF,effortDistance=INF;
    size_t effortOrder=bestOrder;std::vector<double>effort;H2Step effortHydrogen;NetworkEval effortNetwork;
    const size_t tasks=levels.empty()?1:levels.front().size();std::atomic<size_t>completed{0};
    parallel_for(tasks,[&](size_t first){
        std::vector<double>candidate(reference.size());if(!levels.empty())candidate[0]=levels[0][first];
        std::function<void(size_t,size_t)>visit=[&](size_t e,size_t order){
            if(e<levels.size()){for(size_t i=0;i<levels[e].size();++i){candidate[e]=levels[e][i];visit(e+1,order*levels[e].size()+i);}return;}
            check_compute_budget();double prod=0,change=0,distance=0;
            for(size_t j=0;j<candidate.size();++j){prod+=interp_h2(s.elys[j],candidate[j]);change+=candidate[j]-reference[j];distance+=std::abs(candidate[j]-wanted.power_kw[j]);}
            auto hydrogen=h2_step(s,inventory,prod,t);auto net=memo.get(candidate,hydrogen.compressor,available);
            bool accepted=h2_inventory_in_bounds(s,hydrogen.inventory)&&hydrogen.inventory>=reserveAfter-1e-6&&net->feasible;
            double residual=requested-change,absolute=std::abs(residual);
            std::lock_guard<std::mutex>lock(mutex);
            if(!accepted){
                if(distance<rejectedDistance||(distance==rejectedDistance&&order<rejectedOrder)){
                    rejectedDistance=distance;rejectedOrder=order;rejected=candidate;rejectedHydrogen=hydrogen;rejectedNetwork=*net;
                }
                // Rank admissible but limit-violating actions: smallest network excess first, then
                // smallest reserve shortfall, then the usual residual, distance and order.
                if(intervalRedispatch&&h2_inventory_in_bounds(s,hydrogen.inventory)){
                    const double excess=network_limit_excess(s,*net),shortfall=std::max(0.0,reserveAfter-hydrogen.inventory);
                    bool better=!haveEffort;
                    if(!better){
                        if(std::abs(excess-effortExcess)>1e-9)better=excess<effortExcess;
                        else if(std::abs(shortfall-effortShort)>1e-9)better=shortfall<effortShort;
                        else if(absolute!=effortResidual)better=absolute<effortResidual;
                        else if(distance!=effortDistance)better=distance<effortDistance;
                        else better=order<effortOrder;
                    }
                    if(better){haveEffort=true;effortExcess=excess;effortShort=shortfall;effortResidual=absolute;effortDistance=distance;effortOrder=order;effort=candidate;effortHydrogen=hydrogen;effortNetwork=*net;}
                }
                return;
            }
            if(!feasible||absolute<bestResidual||(absolute==bestResidual&&(distance<bestDistance||(distance==bestDistance&&order<bestOrder)))){
                feasible=true;bestResidual=absolute;bestDistance=distance;bestOrder=order;best.power_kw=candidate;best.residual_kw=residual;
                for(size_t j=0;j<candidate.size();++j)best.delta_kw[j]=candidate[j]-reference[j];
            }
        };
        visit(levels.empty()?0:1,first);completed.fetch_add(1);
    },[&]{emit_progress("native_rolling_safety",(int)completed.load(),(int)tasks,intervalRedispatch?"当前区间联合约束重算":"实时动作联合约束校验");});
    if(feasible){for(size_t e=0;e<reference.size();++e)if(std::abs(best.power_kw[e]-wanted.power_kw[e])>1e-7)filtered=true;return best;}
    if(intervalRedispatch&&haveEffort){
        // No admissible action meets every limit under the actual boundary. A controller still has
        // to issue its least-harmful legal command; the excess is reported, not hidden.
        feasible=true;filtered=true;best.power_kw=effort;best.limits_respected=false;
        best.network_excess=effortExcess;best.reserve_shortfall_kg=effortShort;
        double change=0;for(size_t j=0;j<effort.size();++j){best.delta_kw[j]=effort[j]-reference[j];change+=best.delta_kw[j];}
        best.residual_kw=requested-change;rejected=effort;rejectedHydrogen=effortHydrogen;rejectedNetwork=effortNetwork;
    }
    bj::object powers;for(size_t e=0;e<rejected.size();++e)powers[s.elys[e].id]=rejected[e];
    bj::array violations;
    if(rejectedNetwork.grid_net>s.grid.import_limit+1e-6)violations.push_back("grid_import_limit");
    if(rejectedNetwork.grid_net<-s.grid.export_limit-1e-6)violations.push_back("grid_export_limit");
    if(rejectedNetwork.vmin<s.planning_vmin-2e-4)violations.push_back("voltage_lower_limit");
    if(rejectedNetwork.vmax>s.planning_vmax+2e-4)violations.push_back("voltage_upper_limit");
    if(rejectedNetwork.max_loading>1.0005)violations.push_back("line_loading_limit");
    best.rejection=bj::object{{"passed",false},{"stage","intraday_post_feedback"},
        {"constraint",!rejectedNetwork.feasible?"linear_network":"joint_interval_feasibility"},
        {"candidate_not_executed",true},{"first_invalid_period",t},{"label",s.labels[t]},
        {"candidate_power_kw",powers},{"inventory_before_kg",inventory},{"inventory_kg",rejectedHydrogen.inventory},
        {"storage_min_kg",s.h2.smin},{"storage_max_kg",s.h2.smax},{"terminal_reachability_reserve_kg",reserveAfter},
        {"violations",violations},{"model_basis","linearized_network"},{"independent_ac_validation",false},
        {"grid_net_kw",rejectedNetwork.grid_net},{"grid_import_limit_kw",s.grid.import_limit},{"grid_export_limit_kw",s.grid.export_limit},
        {"minimum_voltage_pu",rejectedNetwork.vmin},{"maximum_voltage_pu",rejectedNetwork.vmax},
        {"planning_v_min_pu",s.planning_vmin},{"planning_v_max_pu",s.planning_vmax},{"maximum_line_loading_ratio",rejectedNetwork.max_loading}};
    if(!best.limits_respected){
        best.rejection["candidate_not_executed"]=false;best.rejection["executed_best_effort"]=true;
        best.rejection["network_limit_excess"]=best.network_excess;best.rejection["terminal_reserve_shortfall_kg"]=best.reserve_shortfall_kg;
        if(best.reserve_shortfall_kg>1e-6)best.rejection["violations"].as_array().push_back("terminal_reachability_reserve");
    }
    return best;
}
