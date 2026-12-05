#pragma once
#include <atomic>
#include <condition_variable>
#include <cstdlib>
#include <exception>
#include <fstream>
#include <mutex>
#include <thread>

// One JSON request owns the compute context. Workers only evaluate independent
// hypotheses; the controller still advances physical time on the main thread.
static int compute_threads=1;
static double compute_budget_seconds=0;
static Clock::time_point compute_started;
static std::atomic<long long> network_cache_hits{0},network_cache_misses{0};
struct ComputeBudgetExceeded:std::runtime_error{ComputeBudgetExceeded():std::runtime_error("native compute time budget exhausted"){} };
static void check_compute_budget(){
    if(compute_budget_seconds>0&&std::chrono::duration<double>(Clock::now()-compute_started).count()>=compute_budget_seconds)
        throw ComputeBudgetExceeded();
}
static unsigned allocated_cpu_threads(){
    unsigned available=std::max(1u,std::thread::hardware_concurrency());
#ifndef _WIN32
    std::ifstream quota("/sys/fs/cgroup/cpu.max");std::string amount;double period=0;
    if(quota>>amount>>period){
        if(amount!="max"&&period>0){try{double q=std::stod(amount);if(q>0)available=std::min(available,(unsigned)std::max(1.0,std::ceil(std::min<double>(available,q/period))));}catch(...){} }
    }else{
        std::ifstream qfile("/sys/fs/cgroup/cpu/cpu.cfs_quota_us"),pfile("/sys/fs/cgroup/cpu/cpu.cfs_period_us");double q=0,p=0;
        if((qfile>>q)&&(pfile>>p)&&q>0&&p>0)available=std::min(available,(unsigned)std::max(1.0,std::ceil(std::min<double>(available,q/p))));
    }
#endif
    return available;
}

class ComputePool{
    std::mutex mutex_;std::condition_variable ready_,finished_;
    std::vector<std::thread> workers_;bool stopping_=false;
    size_t generation_=0,count_=0,unfinished_=0;std::atomic<size_t> next_{0};
    std::function<void(size_t)> task_;std::exception_ptr failure_;
    void execute(){
        try{for(;;){size_t index=next_.fetch_add(1,std::memory_order_relaxed);if(index>=count_)break;task_(index);}}
        catch(...){std::lock_guard<std::mutex> lock(mutex_);if(!failure_)failure_=std::current_exception();next_.store(count_,std::memory_order_relaxed);}
    }
    void worker(){
        size_t seen=0;
        for(;;){
            std::unique_lock<std::mutex> lock(mutex_);ready_.wait(lock,[&]{return stopping_||generation_!=seen;});
            if(stopping_)return;seen=generation_;lock.unlock();execute();lock.lock();
            if(--unfinished_==0)finished_.notify_one();
        }
    }
public:
    explicit ComputePool(int threads){
        try{for(int i=1;i<threads;++i)workers_.emplace_back([this]{worker();});}
        catch(...){ {std::lock_guard<std::mutex> lock(mutex_);stopping_=true;}ready_.notify_all();for(auto& t:workers_)t.join();throw; }
    }
    ~ComputePool(){ {std::lock_guard<std::mutex> lock(mutex_);stopping_=true;}ready_.notify_all();for(auto& t:workers_)t.join(); }
    int threads()const{return (int)workers_.size()+1;}
    template<class F>void run(size_t count,F&& task,const std::function<void()>& poll={}){
        if(count<2||workers_.empty()){for(size_t i=0;i<count;++i)task(i);if(poll)poll();return;}
        {std::lock_guard<std::mutex> lock(mutex_);task_=std::forward<F>(task);count_=count;next_=0;failure_=nullptr;unfinished_=workers_.size();++generation_;}
        ready_.notify_all();execute();
        std::unique_lock<std::mutex> lock(mutex_);
        while(unfinished_){if(finished_.wait_for(lock,std::chrono::milliseconds(250))==std::cv_status::timeout&&poll){lock.unlock();try{poll();}catch(...){lock.lock();continue;}lock.lock();}}
        task_=nullptr;auto failure=failure_;lock.unlock();if(failure)std::rethrow_exception(failure);if(poll)poll();
    }
};
static std::unique_ptr<ComputePool> compute_pool;
template<class F>static void parallel_for(size_t count,F&& task,const std::function<void()>& poll={}){
    if(compute_threads<=1||count<2){for(size_t i=0;i<count;++i)task(i);if(poll)poll();return;}
    if(!compute_pool||compute_pool->threads()!=compute_threads)compute_pool=std::make_unique<ComputePool>(compute_threads);
    compute_pool->run(count,std::forward<F>(task),poll);
}
static void configure_compute(const bj::object& req){
    bj::object options;if(auto it=req.find("options");it!=req.end()&&it->value().is_object())options=it->value().as_object();
    int requested=integer(options,"parallel_threads",0);
    if(requested==0){if(const char* value=std::getenv("HGP_NATIVE_THREADS")){try{requested=std::stoi(value);}catch(...){requested=0;}}}
    unsigned available=allocated_cpu_threads();
    compute_threads=std::max(1,std::min(requested>0?std::min(requested,32):8,(int)available));
    compute_started=Clock::now();compute_budget_seconds=num(options,"time_limit_s",0);
    if(!std::isfinite(compute_budget_seconds)||compute_budget_seconds<0)throw std::runtime_error("invalid native compute time budget");
    network_cache_hits=0;network_cache_misses=0;
}
