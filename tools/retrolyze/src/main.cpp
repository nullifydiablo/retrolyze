#include "native.hpp"
#include <shellapi.h>
#include <chrono>
#include <fstream>
#include <stdexcept>
#include <utility>

namespace {
void print(const std::string& s) {
    HANDLE h=GetStdHandle(STD_OUTPUT_HANDLE);
    if (!h || h==INVALID_HANDLE_VALUE) return;
    const auto line=s+"\r\n";
    DWORD n=0;
    WriteFile(h,line.data(),DWORD(line.size()),&n,nullptr);
}

std::uint64_t integer(const std::wstring& text) {
    if (text.empty() || text.find_first_not_of(L"0123456789")!=std::wstring::npos)
        throw std::runtime_error("Expected a nonnegative integer");
    return std::stoull(text);
}

int execute(int argc, wchar_t** argv) {
    using namespace rc;
    Options opt;
    fs::path report;
    try {
        if (argc==1) return gui();
        AttachConsole(ATTACH_PARENT_PROCESS);
        opt.log=print;
        for (int i=1;i<argc;++i) {
            const std::wstring arg=argv[i];
            const auto value=[&]() -> std::wstring {
                if (++i>=argc) throw std::runtime_error("Missing argument for "+utf8(arg));
                return argv[i];
            };
            if (arg==L"--demo") opt.demo=value();
            else if (arg==L"--mode") opt.mode=utf8(value());
            else if (arg==L"--out") opt.out=value();
            else if (arg==L"--recording") opt.recording=value();
            else if (arg==L"--windows") opt.windows=value();
            else if (arg==L"--seed") opt.seed=integer(value());
            else if (arg==L"--cache") opt.cache=value();
            else if (arg==L"--mesh") opt.mesh=value();
            else if (arg==L"--hlae") opt.hlae=value();
            else if (arg==L"--keep") opt.keep=true;
            else if (arg==L"--rays") opt.rays=true;
            else if (arg==L"--report") {
                auto path=fs::path(value());
                if (fs::exists(path)) throw std::runtime_error("Choose a new report path");
                report=std::move(path);
            } else if (arg==L"--threads") {
                auto n=integer(value());
                if (n>16) throw std::runtime_error("Expected 0 to 16 threads");
                opt.threads=unsigned(n);
            } else if (arg==L"--help") {
                print("retrolyze --demo FILE.dem [--mode plan|test|full] [--out NEW_FOLDER] [--rays] "
                      "[--threads 0..16] [--seed N] [--keep] [--recording FOLDER] [--report NEW.json]");
                return 0;
            } else throw std::runtime_error("Unrecognized option "+utf8(arg));
        }
        auto result=run(opt);
        const auto message=result.dump(2);
        if (!report.empty() && !fs::exists(report)) write_text(report,message+"\n");
        print(message);
        return 0;
    } catch (const std::exception& ex) {
        print(ex.what());
        try {
            if (!report.empty() && !fs::exists(report))
                write_text(report, Json{{"error",ex.what()}}.dump(2,' ',false,Json::error_handler_t::replace)+"\n");
            if (argc==1) MessageBoxW(nullptr,wide(ex.what()).c_str(),L"retrolyze",MB_OK|MB_ICONERROR);
        } catch (...) {}
        return 1;
    }
}
} // namespace

int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR, int) {
    int count=0;
    auto args=CommandLineToArgvW(GetCommandLineW(),&count);
    if (!args) return 1;
    int status=execute(count,args);
    LocalFree(args);
    return status;
}
