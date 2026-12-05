#pragma once
#include <cstring>

// Exact bitwise keys, no rounding of power or compressor load. Each cache is
// scoped to one immutable scenario and one physical period. It never merges
// inventory, commitment state, or hypotheses across periods/requests.
class NetworkMemo{
    struct Shard{std::mutex mutex;std::unordered_map<std::string,std::shared_ptr<const NetworkEval>> values;};
    std::array<Shard,16> shards_;size_t per_shard_;
    const Scenario& scenario_;int period_;
public:
    NetworkMemo(const Scenario& scenario,int period,size_t budget_bytes=16*1024*1024):scenario_(scenario),period_(period){
        size_t estimated=256+sizeof(double)*(scenario.buses.size()+scenario.branches.size()+scenario.renewables.size()+scenario.elys.size());
        size_t entries=std::max<size_t>(16,std::min<size_t>(16384,budget_bytes/std::max<size_t>(1,estimated)));
        per_shard_=std::max<size_t>(1,entries/16);
    }
    std::shared_ptr<const NetworkEval> get(const std::vector<double>& power,double compressor,const std::vector<double>& available){
        std::string key(sizeof(double)*(power.size()+1),'\0');
        std::memcpy(key.data(),&compressor,sizeof(double));
        if(!power.empty())std::memcpy(key.data()+sizeof(double),power.data(),power.size()*sizeof(double));
        auto& shard=shards_[std::hash<std::string>{}(key)%shards_.size()];
        {std::lock_guard<std::mutex> lock(shard.mutex);auto it=shard.values.find(key);if(it!=shard.values.end()){network_cache_hits.fetch_add(1,std::memory_order_relaxed);return it->second;}}
        check_compute_budget();network_cache_misses.fetch_add(1,std::memory_order_relaxed);
        auto value=std::make_shared<NetworkEval>(linear_network(scenario_,period_,power,compressor,available));
        {std::lock_guard<std::mutex> lock(shard.mutex);auto it=shard.values.find(key);if(it!=shard.values.end())return it->second;
            if(shard.values.size()<per_shard_)shard.values.emplace(std::move(key),value);}
        return value;
    }
};
