#include "native.hpp"
#include "mesh.hpp"
#include "takes.hpp"
#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <deque>
#include <exception>
#include <fstream>
#include <iomanip>
#include <map>
#include <mutex>
#include <regex>
#include <sstream>
#include <stdexcept>
#include <thread>
#include <utility>

namespace rc {
namespace {
using Clock = std::chrono::steady_clock;
using Windows = std::map<std::pair<std::string,size_t>,Json>;

double seconds(Clock::time_point start) {
    return std::chrono::duration<double>(Clock::now()-start).count();
}
std::string number(size_t n, int length) {
    std::ostringstream out;
    out << std::setw(length) << std::setfill('0') << n;
    return out.str();
}
void require(bool ok, const std::string& message) {
    if (!ok) throw std::runtime_error(message);
}

class Writers {
    struct Work {
        fs::path file;
        Plane pixels;
    };
    std::mutex mutex_;
    std::condition_variable changed_;
    std::deque<Work> queue_;
    bool closing_ = false;
    std::exception_ptr error_;
    std::vector<std::thread> threads_;
    void worker() {
        try {
            for (;;) {
                Work item;
                {
                    std::unique_lock<std::mutex> lock(mutex_);
                    changed_.wait(lock,[&]{return closing_ || !queue_.empty();});
                    if (queue_.empty()) return;
                    item = std::move(queue_.front());
                    queue_.pop_front();
                }
                changed_.notify_all();
                save_png(item.file,item.pixels);
            }
        } catch (...) {
            std::lock_guard<std::mutex> lock(mutex_);
            error_=std::current_exception();
            closing_=true;
            queue_.clear();
            changed_.notify_all();
        }
    }
    void close() {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            closing_=true;
        }
        changed_.notify_all();
        for (auto& thread:threads_) if (thread.joinable()) thread.join();
    }
public:
    Writers() {
        try {
            for (int n=0;n<2;++n) threads_.emplace_back([this]{worker();});
        } catch (...) { close(); throw; }
    }
    ~Writers() { close(); }
    void add(fs::path file, Plane pixels) {
        std::unique_lock<std::mutex> lock(mutex_);
        changed_.wait(lock,[&]{return queue_.size()<16 || closing_;});
        if (error_) std::rethrow_exception(error_);
        queue_.push_back({std::move(file),std::move(pixels)});
        changed_.notify_one();
    }
    void finish() {
        close();
        if (error_) std::rethrow_exception(error_);
    }
};

Windows load_windows(const fs::path& file) {
    Windows result;
    if (file.empty()) return result;
    std::ifstream stream(file);
    require(bool(stream),"Cannot read crop positions");
    std::string line;
    while (std::getline(stream,line)) {
        if (line.empty()) continue;
        auto v=Json::parse(line);
        auto& w=result[{v.at("sequence").get<std::string>(),v.at("frame_id").get<size_t>()}];
        const auto player=v.at("player").get<std::string>();
        require(!w.contains(player),"Duplicate crop in window index");
        w[player]=v.at("window_xywh");
    }
    return result;
}

void increment(Json& counts, const std::string& key) {
    if (!key.empty()) counts[key]=counts.value(key,0)+1;
}

Json save_clip(const Options& opt, const fs::path& take, const Json& job, const Json& metadata,
               const Json& smokes, const Mesh* mesh, const Windows& windows, std::mt19937_64& rng,
               std::ofstream& index) {
    const auto started=Clock::now();
    const auto key=job.at("key").get<std::string>();
    const auto dest=fs::path("clips")/key;
    auto clip=opt.out/dest;
    fs::create_directories(clip.parent_path());
    const auto staging=fs::path(clip.native()+L".partial");
    require(!fs::exists(clip) && fs::create_directory(staging),"This view already exists");
    auto part=staging/"annotations.jsonl";
    std::ofstream labels(part,std::ios::binary);
    labels.exceptions(std::ios::badbit|std::ios::failbit);
    Writers writers;
    size_t crops=0,valid=0,small=0;
    double last=-1.0;
    Json flags=Json::object(), heads=Json::object();
    opt.log("Processing "+key+" ("+std::to_string(metadata.size())+" frames)");
    decode(opt,take,job.at("enemies").size(),metadata,[&](size_t i,const std::vector<Plane>& layers) {
        const auto& view=metadata.at(i);
        const auto location=windows.find({key,i});
        Json fixed;
        if (location!=windows.end()) {
            fixed=view;
            fixed["windows"]=location->second;
        }
        auto result=process_frame(job,fixed.is_null()?view:fixed,smokes,layers,rng);
        if (result.flag!="outside_view") {
            const double tick=view.at("tick").get<double>();
            require(tick>=last,"Demo time moved backwards within a recording");
            last=tick;
            ++valid;
        }
        increment(flags,result.flag);
        small+=size_t(result.small);
        for (auto& sample : result.samples) {
            auto& row=sample.annotation;
            if (mesh) row["rays"]=mesh->analyze(row.at("camera_xyz"),row.at("points_xyz"));
            row.erase("points_xyz");
            const auto name=number(crops/1000,6)+"/"+number(crops,9)+".png";
            const auto image="images/"+name, cutout="cutouts/"+name;
            if (crops%1000==0) {
                fs::create_directories((staging/image).parent_path());
                fs::create_directories((staging/cutout).parent_path());
            }
            writers.add(staging/image,std::move(sample.image));
            writers.add(staging/cutout,std::move(sample.cutout));
            row["image"]=image;
            row["cutout"]=cutout;
            labels<<row.dump()<<'\n';
            increment(heads,row.at("head").at("state").get<std::string>());
            ++crops;
        }
        if ((i+1)%512==0)
            opt.log(key+"   "+std::to_string(i+1)+"/"+std::to_string(metadata.size())+
                    " frames   "+std::to_string(crops)+" crops");
    });
    writers.finish();
    labels.close();
    require(valid>0,"No valid player camera samples in "+key);
    check_stop(opt);
    Json stats={{"frames",metadata.size()},{"in_range_frames",valid},{"crops",crops},
        {"below_minimum",small},{"views",1},{"head_states",heads},{"frame_flags",flags},
        {"raycasts",bool(mesh)},{"tick_interval",{job.at("start"),job.at("end")}}};
    write_text(staging/"summary.json",stats.dump(2)+"\n");
    // Only promote the clip and merge its index once every layer and PNG has finished.
    fs::rename(staging,clip);
    std::ifstream ready(clip/"annotations.jsonl");
    std::string line;
    while (std::getline(ready,line)) {
        auto row=Json::parse(line);
        for (const auto* name : {"image","cutout"})
            row[name]=(dest/row.at(name).get<std::string>()).generic_u8string();
        index<<row.dump()<<'\n';
    }
    require(ready.eof(),"Cannot read the completed view index");
    index.flush();
    stats["processing_seconds"]=seconds(started);
    opt.log(key+" complete   "+std::to_string(crops)+" crops   "+
          std::to_string(int(metadata.size()/std::max(0.001,seconds(started))))+" processing fps");
    return stats;
}

void reprocess(const Options& opt, const Json& plan, const Save& save) {
    const auto root=fs::canonical(opt.recording);
    std::ifstream script(root/"session.js");
    std::string line;
    require(bool(std::getline(script,line)),"Missing session.js in the retained recording");
    auto pos=line.find(" = ");
    require(pos!=std::string::npos && (line.substr(0,pos)=="globalThis.RETROLYZE" ||
            line.substr(0,pos)=="globalThis.FRAMESIFT") && line.back()==';',"Unsupported recording plan");
    // Only parse the first JSON literal, never evaluate retained scripts.
    auto saved=Json::parse(line.substr(pos+3,line.size()-pos-4));
    const auto& jobs=plan.at("jobs");
    require(saved.at("fps")==64 && saved.at("jobs").size()==jobs.size() &&
            fs::equivalent(opt.demo,fs::path(wide(saved.at("demo").get<std::string>()))),
            "The demo or mode differs from the saved recording");
    for (size_t i=0;i<jobs.size();++i) {
        check_stop(opt);
        const auto& job=jobs.at(i);
        const auto& old=saved.at("jobs").at(i);
        Json actors=Json::array();
        for (auto& actor:job.at("enemies")) actors.push_back(actor.at("steamid"));
        require(job.at("viewer").at("steamid")==old.at("pov") && actors==old.at("enemies") &&
                job.at("start")==old.at("start") && job.at("end")==old.at("end"),
                "The saved roster or tick range differs from the current plan");
        const auto clip=root/job.at("key").get<std::string>();
        const auto take=completed_take(clip,[&]{check_stop(opt);},std::chrono::milliseconds(0));
        save(take,job,Json::parse(read_text(clip/"frames.json")));
    }
}

std::unique_ptr<Mesh> geometry(const Options& opt,const std::string& map) {
    if (opt.mesh.empty() && !opt.rays) return nullptr;
    auto mesh=opt.mesh;
    if (mesh.empty()) {
        const auto game=find_game().parent_path().parent_path().parent_path();
        const auto inf=read_text(game/"csgo/steam.inf");
        std::smatch match;
        require(std::regex_search(inf,match,std::regex(R"(ClientVersion\s*=\s*(\d+))")),
                "No installed game version found");
        auto root=opt.cache.empty()?app_dir()/"maps":opt.cache;
        mesh=root/match[1].str()/"geometry"/(map+".mesh");
    }
    require(mesh.filename().u8string()==map+".mesh" && fs::is_regular_file(mesh),
            "No matching geometry for "+map+". Supply --mesh or turn off map rays.");
    opt.log("Loading "+mesh.filename().u8string());
    return std::make_unique<Mesh>(mesh);
}
} // namespace

Json run(const Options& options) {
    const auto started=Clock::now();
    Options opt=options;
    require(!opt.demo.empty(),"Select an unpacked .dem file");
    require(opt.mode=="plan" || opt.mode=="test" || opt.mode=="full","Expected plan, test or full");
    opt.demo=fs::absolute(opt.demo).lexically_normal();
    if (opt.mode!="plan") {
        require(!opt.out.empty() && !fs::exists(opt.out),"Choose a new output directory");
        opt.out=fs::absolute(opt.out).lexically_normal();
    }
    if (!opt.threads) opt.threads=std::clamp(std::thread::hardware_concurrency()/2,1u,8u);
    require(opt.threads<=16,"Choose 1 to 16 RGB decoder threads or 0 for automatic");
    opt.hlae=opt.hlae.empty()?app_dir()/"HLAE/HLAE.exe":fs::absolute(opt.hlae);
    auto plan=plan_demo(opt);
    Json report={{"map",plan.at("map")},{"players",plan.at("players")},{"rounds",plan.at("rounds")},
                 {"views",plan.at("views")},{"frames",plan.at("frames")},{"mode",opt.mode},{"complete",true}};
    opt.log(report.at("map").get<std::string>()+"   "+report.at("views").dump()+
        " views   "+report.at("frames").dump()+" estimated frames");
    if (opt.mode=="plan") return report;
    auto mesh=geometry(opt,plan.at("map").get<std::string>());
    auto windows=load_windows(opt.windows);
    std::mt19937_64 rng(opt.seed ? opt.seed : (std::uint64_t(std::random_device{}())<<32)^std::random_device{}());
    report.update(Json{{"views",0},{"frames",0},{"crops",0},{"complete",false},{"raycasts",bool(mesh)},
                       {"threads",opt.threads},{"clips",Json::object()}});
    opt.log(std::to_string(opt.threads)+" RGB decoder threads, two PNG writers");
    check_stop(opt);
    if (!opt.recording.empty()) {
        auto ffmpeg=opt.hlae.parent_path()/"ffmpeg/bin/ffmpeg.exe";
        require(sha256(ffmpeg)=="2ce797a0f88d7f067180338fb227f7b1928ea727bd9a4d7a1d022f7c52af71a3",
                "Use the packaged FFmpeg 7.1 executable.");
    }
    require(fs::create_directories(opt.out),"Output directory already exists");
    std::ofstream index(opt.out/"annotations.jsonl",std::ios::binary);
    index.exceptions(std::ios::badbit|std::ios::failbit);
    const Save save=[&](const fs::path& take,const Json& job,const Json& metadata) {
        auto stats=save_clip(opt,take,job,metadata,plan.at("smokes"),mesh.get(),windows,rng,index);
        for (const auto* k:{"frames","crops","views"})
            report[k]=report.at(k).get<size_t>()+stats.at(k).get<size_t>();
        report["clips"][job.at("key").get<std::string>()]=std::move(stats);
    };
    if (opt.recording.empty()) record(opt,plan,find_game(),steam_path(),save);
    else reprocess(opt,plan,save);
    index.close();
    check_stop(opt);
    report["complete"]=true;
    report["elapsed_seconds"]=seconds(started);
    write_text(opt.out/"summary.json",report.dump(2)+"\n");
    return report;
}
} // namespace rc
