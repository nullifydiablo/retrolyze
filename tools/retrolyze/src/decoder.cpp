#include "native.hpp"
#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <exception>
#include <limits>
#include <mutex>
#include <stdexcept>
#include <thread>
#include <utility>

namespace rc {
namespace {
using namespace std::chrono_literals;

void wait_closed(const fs::path& path,const Options& opt, std::chrono::steady_clock::time_point deadline) {
    for (;;) {
        check_stop(opt);
        Handle h(CreateFileW(path.c_str(), GENERIC_READ, 0, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr));
        LARGE_INTEGER n{};
        if (h.h != INVALID_HANDLE_VALUE && GetFileSizeEx(h.h,&n) && n.QuadPart > 100) return;
        if (std::chrono::steady_clock::now() >= deadline)
            throw std::runtime_error("Missing or incomplete video layer " + path.u8string());
        std::this_thread::sleep_for(80ms);
    }
}

std::vector<std::wstring> arguments(const fs::path& layer, bool color, unsigned threads) {
    // Preserve native timestamps. A rejected timestamp forces a length mismatch.
    // Per-frame PNM headers also let us check dimensions before accepting any pixels.
    return {L"-hide_banner",L"-loglevel",L"error",L"-nostdin",L"-xerror",L"-copyts",
        L"-threads",std::to_wstring(color ? threads : 1),L"-thread_type",L"frame",
        L"-i",layer.native(),L"-map",L"0:v:0",L"-filter_threads",L"1",
        L"-vf",LR"(select=lte(abs(t-n/64)\,0.00105))",L"-fps_mode",L"passthrough",
        L"-c:v",color ? L"ppm":L"pgm",L"-threads:v",L"1",L"-pix_fmt",color ? L"rgb24":L"gray",
        L"-f",L"image2pipe",L"pipe:1"};
}

// One buffered frame per plane. The reader can continue filling its pipe while the
// consumer checks visibility on the previous frame. No unbounded media queues.
class Layer {
    const std::string label_;
    Pipe pipe_;
    std::mutex mutex_;
    std::condition_variable ready_;
    Plane next_;
    bool filled_ = false, done_ = false, stop_ = false;
    std::exception_ptr failure_;
    std::thread worker_;

    void exact(void* p, size_t n) {
        auto* dst = static_cast<unsigned char*>(p);
        while (n) {
            const auto bytes = pipe_.read(dst, static_cast<DWORD>(n));
            if (!bytes) throw std::runtime_error("Short layer or invalid presentation time in " + label_);
            dst += bytes;
            n -= bytes;
        }
    }
    void produce(size_t count) {
        try {
            const auto header = std::string(next_.channels == 3 ? "P6\n":"P5\n")
                + std::to_string(next_.width) + " " + std::to_string(next_.height) + "\n255\n";
            std::string got(header.size(), '\0');
            const size_t length = size_t(next_.width)*next_.height*next_.channels;
            for (size_t i=0; i<count; ++i) {
                {
                    std::unique_lock<std::mutex> lock(mutex_);
                    ready_.wait(lock, [&]{ return stop_ || !filled_; });
                    if (stop_) return;
                }
                exact(got.data(),got.size());
                if (got != header) throw std::runtime_error("Wrong resolution or invalid frame header in "+label_);
                next_.data.resize(length);
                exact(next_.data.data(),length);
                {
                    std::lock_guard<std::mutex> lock(mutex_);
                    filled_ = true;
                }
                ready_.notify_one();
            }
            char extra;
            if (pipe_.read(&extra,1)) throw std::runtime_error("Extra frames in "+label_);
            pipe_.finish();
        } catch (...) {
            std::lock_guard<std::mutex> lock(mutex_);
            failure_ = std::current_exception();
        }
        {
            std::lock_guard<std::mutex> lock(mutex_);
            done_ = true;
        }
        ready_.notify_one();
    }
public:
    Layer(const fs::path& file,const fs::path& exe,bool rgb,int w,int h,size_t count,unsigned threads)
        : label_(file.parent_path().filename().u8string()), pipe_(exe, arguments(file,rgb,threads)),
          next_{w,h,rgb ? 3:1,{}}, worker_([this,count] { produce(count); }) {}
    ~Layer() {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            stop_ = true;
        }
        ready_.notify_one();
        pipe_.stop();
        worker_.join();
    }
    void consume(Plane* dst, const Options& opt) {
        std::unique_lock<std::mutex> lock(mutex_);
        const auto until = std::chrono::steady_clock::now()+60s;
        while (!(dst && filled_) && !done_) {
            check_stop(opt);
            if (std::chrono::steady_clock::now() >= until)
                throw std::runtime_error("Decoder timed out on "+label_);
            ready_.wait_for(lock,100ms);
        }
        if (failure_) std::rethrow_exception(failure_);
        if (dst) {
            if (!filled_) throw std::runtime_error("Missing frame in "+label_);
            dst->width=next_.width;
            dst->height=next_.height;
            dst->channels=next_.channels;
            dst->data.swap(next_.data);
            filled_=false;
            lock.unlock();
            ready_.notify_one();
        }
    }
};
} // namespace

void decode(const Options& opt,const fs::path& take,size_t enemies,const Json& metadata,
            const std::function<void(size_t,const std::vector<Plane>&)>& consume) {
    if (!metadata.is_array() || metadata.empty() || enemies > 64)
        throw std::runtime_error("Expected camera samples and a valid roster");
    const int w = metadata.at(0).at("width").get<int>(), h = metadata.at(0).at("height").get<int>();
    if (w <= 0 || h <= 0 || int64_t(w)*h > 33554432) throw std::runtime_error("Invalid recording dimensions");
    std::vector<std::string> names{"rgb","head","viewmodel","particlesblack","particleswhite"};
    for (size_t i=0;i<enemies;++i) names.push_back("body"+std::to_string(i));
    auto exe = opt.hlae.parent_path() / "ffmpeg/bin/ffmpeg.exe";
    std::vector<std::unique_ptr<Layer>> layers;
    const auto deadline = std::chrono::steady_clock::now()+45s;
    for (auto& name : names) wait_closed(take/name/"video.mkv",opt,deadline);
    for (auto& name : names) {
        layers.push_back(std::make_unique<Layer>(take/name/"video.mkv",exe,name=="rgb",w,h,
                                                  metadata.size(),opt.threads));
    }
    std::vector<Plane> planes(names.size());
    for (size_t n=0;n<metadata.size();++n) {
        check_stop(opt);
        if (metadata.at(n).at("index") != n) throw std::runtime_error("Camera index and video frame disagree");
        for (size_t j=0;j<layers.size();++j) layers[j]->consume(&planes[j],opt);
        consume(n,planes);
    }
    for (auto& layer : layers) layer->consume(nullptr,opt);
}
} // namespace rc
