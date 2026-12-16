#include "native.hpp"

#include <commctrl.h>
#include <shellapi.h>
#include <shlobj.h>
#include <shobjidl.h>
#include <wrl/client.h>

#include <algorithm>
#include <array>
#include <atomic>
#include <cstdint>
#include <cwchar>
#include <filesystem>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <system_error>
#include <thread>
#include <utility>
#include <vector>

// The native progress marquee and cue banners use Common Controls v6.
#pragma comment(linker, "/manifestdependency:\"type='win32' name='Microsoft.Windows.Common-Controls' version='6.0.0.0' processorArchitecture='amd64' publicKeyToken='6595b64144ccf1df' language='*'\"")

namespace rc {
namespace {
using Microsoft::WRL::ComPtr;
constexpr COLORREF paper = RGB(244, 247, 250), ink = RGB(21, 37, 54), muted = RGB(72, 95, 113);
constexpr COLORREF accent = RGB(0, 105, 91), error = RGB(162, 54, 35), white = RGB(255, 255, 255);
constexpr wchar_t windowClass[] = L"retrolyze.offline.export";
constexpr std::array<unsigned, 7> threadCounts{0, 1, 2, 4, 6, 8, 12};
enum Control {
    Demo = 100, ChooseDemo, Output, ChooseParent, Rays, Threads,
    Plan, Test, Full, Cancel, Open, Progress, Status, Details, Log, Count
};

std::wstring display(const std::string& text) {
    try { return wide(text); }
    catch (...) { return L"Unable to display the recorder message."; }
}

std::wstring text(HWND control) {
    std::wstring result(static_cast<std::size_t>(GetWindowTextLengthW(control)) + 1, L'\0');
    result.resize(GetWindowTextW(control, result.data(), static_cast<int>(result.size())));
    const auto start = result.find_first_not_of(L" \t\"");
    return start == result.npos ? L"" : result.substr(start, result.find_last_not_of(L" \t\"") - start + 1);
}

fs::path documents() {
    PWSTR raw = nullptr;
    const auto hr = SHGetKnownFolderPath(FOLDERID_Documents, KF_FLAG_DEFAULT, nullptr, &raw);
    std::unique_ptr<wchar_t, decltype(&CoTaskMemFree)> value(raw, CoTaskMemFree);
    if (FAILED(hr) || !raw) throw std::runtime_error("Unable to locate your Documents folder.");
    return fs::path(raw);
}

fs::path demo_folder() {
    try {
        const auto p = find_game().parent_path().parent_path().parent_path() / L"csgo";
        if (fs::is_directory(p)) return p;
    } catch (const std::exception&) {}
    return documents();
}

fs::path choose(HWND owner, const fs::path& initial, bool folder) {
    ComPtr<IFileOpenDialog> dialog;
    if (FAILED(CoCreateInstance(CLSID_FileOpenDialog, nullptr, CLSCTX_INPROC_SERVER,
                                IID_PPV_ARGS(dialog.GetAddressOf()))))
        throw std::runtime_error("Cannot open the Windows file browser.");
    const DWORD flags = FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST | FOS_NOCHANGEDIR | FOS_DONTADDTORECENT |
                        (folder ? FOS_PICKFOLDERS : FOS_FILEMUSTEXIST);
    if (FAILED(dialog->SetOptions(flags))) throw std::runtime_error("Cannot configure the file browser.");
    dialog->SetTitle(folder ? L"Choose the parent of a new export folder" : L"Select a CS2 demo");
    static const COMDLG_FILTERSPEC demos[]{{L"CS2 demo", L"*.dem"}};
    if (!folder) dialog->SetFileTypes(1, demos);
    ComPtr<IShellItem> item;
    if (SUCCEEDED(SHCreateItemFromParsingName(initial.c_str(), nullptr, IID_PPV_ARGS(item.GetAddressOf()))))
        dialog->SetFolder(item.Get());
    const HRESULT hr = dialog->Show(owner);
    if (hr == HRESULT_FROM_WIN32(ERROR_CANCELLED)) return {};
    if (FAILED(hr) || FAILED(dialog->GetResult(item.ReleaseAndGetAddressOf())))
        throw std::runtime_error("Unable to read the selection.");
    PWSTR raw = nullptr;
    const auto result = item->GetDisplayName(SIGDN_FILESYSPATH, &raw);
    std::unique_ptr<wchar_t, decltype(&CoTaskMemFree)> value(raw, CoTaskMemFree);
    if (FAILED(result) || !raw) throw std::runtime_error("Select a file or folder on a local drive.");
    return fs::path(raw);
}

fs::path new_output(const fs::path& parent, const fs::path& demo) {
    std::wstring name;
    for (auto c : demo.stem().wstring()) {
        if ((c >= L'a' && c <= L'z') || (c >= L'A' && c <= L'Z') || (c >= L'0' && c <= L'9')) name += c;
        else if (!name.empty() && name.back() != L'-') name += L'-';
        if (name.size() == 24) break;
    }
    if (!name.empty() && name.back() == L'-') name.pop_back();
    if (name.empty()) name = L"match";
    SYSTEMTIME now{};
    GetLocalTime(&now);
    wchar_t stamp[32]{};
    swprintf_s(stamp, L"-%04d%02d%02d-%02d%02d%02d", now.wYear, now.wMonth, now.wDay,
               now.wHour, now.wMinute, now.wSecond);
    const auto base = name + stamp;
    auto result = parent / base;
    for (int i = 2; fs::exists(result); ++i) result = parent / (base + L"-" + std::to_wstring(i));
    return result;
}

std::wstring summary(const Json& report, bool plan) {
    std::wstring s = display(report.value("map", ""));
    for (auto key : {"rounds", "players", "views", "frames", "crops"}) {
        const auto value = report.find(key);
        if (value == report.end() || !value->is_number_integer()) continue;
        auto digits = std::to_wstring(value->get<std::uint64_t>());
        const bool single = digits == L"1";
        for (auto n = digits.size(); n > 3; n -= 3) digits.insert(n - 3, 1, L',');
        if (!s.empty()) s += L"   \u00b7   ";
        auto label = wide(key);
        if (single) label.pop_back();
        s += digits + (plan && label.find(L"frame") == 0 ? L" estimated " : L" ") + label;
    }
    return s;
}

class Window {
    HWND hwnd{};
    std::array<HWND, Count - Demo> controls{};
    HFONT regular{}, bold{}, hintFont{}, brand{}, fixed{};
    int dpi = 96;
    COLORREF statusColor = ink;
    fs::path parent = documents() / L"retrolyze", latest, current, suggested;
    std::string mode;
    std::atomic<bool> stop{false}, finished{false};
    bool closing = false;
    std::thread worker;
    std::mutex lock;
    std::vector<std::string> messages;
    Json result;
    std::string failure;

    HWND ctl(Control id) const { return controls[id - Demo]; }
    int px(int n) const { return MulDiv(n, dpi, 96); }
    bool busy() const { return worker.joinable(); }

    void reset_fonts() {
        for (auto font : {regular, bold, hintFont, brand, fixed}) if (font) DeleteObject(font);
    }

    void fonts() {
        reset_fonts();
        auto font = [&](int size, int weight, const wchar_t* face) {
            return CreateFontW(-px(size), 0, 0, 0, weight, FALSE, FALSE, FALSE, DEFAULT_CHARSET,
                               OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, CLEARTYPE_QUALITY, DEFAULT_PITCH, face);
        };
        regular = font(14, FW_NORMAL, L"Segoe UI");
        hintFont = font(13, FW_NORMAL, L"Segoe UI");
        bold = font(15, FW_SEMIBOLD, L"Segoe UI");
        brand = font(26, FW_BOLD, L"Segoe UI");
        fixed = font(13, FW_NORMAL, L"Consolas");
        for (auto field : controls) {
            const auto f = field == ctl(Log) ? fixed : field == ctl(Status) ? bold : regular;
            SendMessageW(field, WM_SETFONT, reinterpret_cast<WPARAM>(f), TRUE);
        }
        for (auto id : {Demo, Output, Log})
            SendMessageW(ctl(id), EM_SETMARGINS, EC_LEFTMARGIN | EC_RIGHTMARGIN, MAKELPARAM(px(7), px(7)));
    }

    void create() {
        auto add = [&](Control id, const wchar_t* type, const wchar_t* label, DWORD style, DWORD ex = 0) {
            const auto field = CreateWindowExW(ex, type, label, WS_CHILD | WS_VISIBLE | style,
                0, 0, 1, 1, hwnd, reinterpret_cast<HMENU>(static_cast<INT_PTR>(id)), GetModuleHandleW(nullptr), nullptr);
            if (!field) throw std::runtime_error("Unable to create a window control.");
            controls[id - Demo] = field;
        };
        auto button = [&](Control id, const wchar_t* label) {
            add(id, L"BUTTON", label, WS_TABSTOP | BS_OWNERDRAW);
        };
        add(Demo, L"EDIT", L"", WS_TABSTOP | ES_AUTOHSCROLL, WS_EX_CLIENTEDGE);
        SendMessageW(ctl(Demo), EM_SETCUEBANNER, FALSE, reinterpret_cast<LPARAM>(L"Choose a .dem file"));
        button(ChooseDemo, L"Browse\u2026");
        add(Output, L"EDIT", L"", WS_TABSTOP | ES_AUTOHSCROLL, WS_EX_CLIENTEDGE);
        button(ChooseParent, L"Browse\u2026");
        add(Rays, L"BUTTON", L"Include map rays using bundled geometry", WS_TABSTOP | BS_AUTOCHECKBOX);
        SendMessageW(ctl(Rays), BM_SETCHECK, BST_CHECKED, 0);
        add(Threads, L"COMBOBOX", L"", WS_TABSTOP | CBS_DROPDOWNLIST | WS_VSCROLL);
        for (auto n : threadCounts) {
            const std::wstring label = n ? std::to_wstring(n) : L"Auto";
            SendMessageW(ctl(Threads), CB_ADDSTRING, 0, reinterpret_cast<LPARAM>(label.c_str()));
        }
        SendMessageW(ctl(Threads), CB_SETCURSEL, 0, 0);
        button(Plan, L"Check plan");
        button(Test, L"Quick test");
        button(Full, L"Full export");
        button(Cancel, L"Cancel");
        button(Open, L"Open result");
        add(Progress, PROGRESS_CLASSW, L"", PBS_MARQUEE);
        add(Status, L"STATIC", L"Select a demo to start", SS_CENTERIMAGE | SS_ENDELLIPSIS | SS_NOPREFIX);
        add(Details, L"STATIC", L"Check plan reads the demo without opening CS2.", SS_ENDELLIPSIS | SS_NOPREFIX);
        add(Log, L"EDIT", L"", WS_TABSTOP | ES_READONLY | ES_MULTILINE | ES_AUTOVSCROLL | WS_VSCROLL,
            WS_EX_CLIENTEDGE);
        SendMessageW(ctl(Log), EM_SETLIMITTEXT, 1024 * 1024, 0);
        fonts();
        update_controls();
        if (!SetTimer(hwnd, 1, 100, nullptr)) throw std::runtime_error("Unable to start the progress timer.");
    }

    void layout() {
        RECT area{};
        GetClientRect(hwnd, &area);
        const int width = MulDiv(area.right, 96, dpi), height = MulDiv(area.bottom, 96, dpi);
        auto move = [&](Control id, int x, int y, int w, int h) {
            MoveWindow(ctl(id), px(x), px(y), px(std::max(1, w)), px(std::max(1, h)), TRUE);
        };
        move(Demo, 128, 78, width - 258, 28);
        move(ChooseDemo, width - 120, 76, 96, 32);
        move(Output, 128, 120, width - 258, 28);
        move(ChooseParent, width - 120, 118, 96, 32);
        move(Rays, 24, 181, width - 265, 29);
        move(Threads, width - 120, 182, 96, 230);
        move(Plan, 24, 330, 118, 36);
        move(Test, 152, 330, 118, 36);
        move(Full, 280, 330, 124, 36);
        move(Cancel, width - 130, 330, 106, 36);
        move(Progress, 24, 380, width - 48, 5);
        move(Status, 24, 396, width - 170, 30);
        move(Open, width - 136, 395, 112, 32);
        move(Details, 24, 430, width - 48, 22);
        move(Log, 24, 457, width - 48, height - 477);
        InvalidateRect(hwnd, nullptr, TRUE);
    }

    static void fill(HDC dc, RECT rect, COLORREF color) {
        SetDCBrushColor(dc, color);
        FillRect(dc, &rect, static_cast<HBRUSH>(GetStockObject(DC_BRUSH)));
    }

    void paint() {
        PAINTSTRUCT ps{};
        HDC dc = BeginPaint(hwnd, &ps);
        RECT area{};
        GetClientRect(hwnd, &area);
        fill(dc, area, paper);
        fill(dc, {0, 0, area.right, px(60)}, ink);
        fill(dc, {px(24), px(220), area.right - px(24), px(316)}, RGB(226, 241, 239));
        fill(dc, {px(24), px(220), px(27), px(316)}, accent);
        SetBkMode(dc, TRANSPARENT);
        auto label = [&](int x, int y, int h, const wchar_t* title, HFONT font, COLORREF color, bool right = false) {
            RECT bounds{px(x), px(y), area.right - px(24), px(y + h)};
            SelectObject(dc, font);
            SetTextColor(dc, color);
            DrawTextW(dc, title, -1, &bounds, DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX | (right ? DT_RIGHT : DT_LEFT));
        };
        label(24, 0, 60, L"retrolyze", brand, RGB(122, 235, 206));
        label(24, 0, 60, L"Offline CS2 demo exporter", regular, white, true);
        label(24, 76, 32, L"Demo file", bold, ink);
        label(24, 118, 32, L"New output", bold, ink);
        label(128, 150, 23, L"Browse for a parent folder or enter a new folder name.", hintFont, muted);
        label(MulDiv(area.right, 96, dpi) - 222, 180, 29, L"RGB threads", regular, ink);
        label(40, 227, 20, L"128 \u00d7 128 screenshots retain the scene and place the player randomly in each crop.", regular, ink);
        label(40, 247, 20, L"Each crop includes a matching transparent cutout. Quick test records up to 128 ticks.", regular, ink);
        label(40, 267, 20, L"Full export can take hours. Close CS2 and leave Steam running before recording.", regular, ink);
        label(40, 287, 20, L"HLAE opens CS2 for offline replay. Never join a server from the recording window.", regular, accent);
        EndPaint(hwnd, &ps);
    }

    void draw_button(const DRAWITEMSTRUCT& item) const {
        const bool off = item.itemState & ODS_DISABLED, pressed = item.itemState & ODS_SELECTED;
        const bool primary = item.CtlID == Full;
        COLORREF color = off ? RGB(232, 237, 241) : primary ? (pressed ? RGB(0, 79, 69) : accent)
                                                               : (pressed ? RGB(216, 233, 232) : white);
        HDC dc = item.hDC;
        const int saved = SaveDC(dc);
        RECT rect = item.rcItem;
        fill(dc, rect, paper);
        SelectObject(dc, GetStockObject(DC_BRUSH));
        SetDCBrushColor(dc, color);
        SelectObject(dc, GetStockObject(DC_PEN));
        SetDCPenColor(dc, primary && !off ? color : RGB(196, 208, 218));
        RoundRect(dc, rect.left, rect.top, rect.right, rect.bottom, px(10), px(10));
        SelectObject(dc, primary ? bold : regular);
        SetBkMode(dc, TRANSPARENT);
        SetTextColor(dc, off ? RGB(110, 126, 140) : primary ? white : ink);
        DrawTextW(dc, text(item.hwndItem).c_str(), -1, &rect, DT_SINGLELINE | DT_CENTER | DT_VCENTER);
        if (item.itemState & ODS_FOCUS) {
            InflateRect(&rect, -px(4), -px(4));
            DrawFocusRect(dc, &rect);
        }
        RestoreDC(dc, saved);
    }

    void update_controls() {
        for (auto id : {Demo, ChooseDemo, Output, ChooseParent, Rays, Threads, Plan, Test, Full})
            EnableWindow(ctl(id), !busy());
        EnableWindow(ctl(Cancel), busy() && !stop.load());
        EnableWindow(ctl(Open), !busy() && !latest.empty());
        SendMessageW(ctl(Progress), PBM_SETMARQUEE, busy(), 28);
    }

    void status(const wchar_t* title, const std::wstring& detail, COLORREF color = ink) {
        statusColor = color;
        SetWindowTextW(ctl(Status), title);
        SetWindowTextW(ctl(Details), detail.c_str());
    }

    void append(const std::wstring& line) {
        auto field = ctl(Log);
        if (GetWindowTextLengthW(field) > 180000) {
            SendMessageW(field, EM_SETSEL, 0, 60000);
            SendMessageW(field, EM_REPLACESEL, FALSE, reinterpret_cast<LPARAM>(L""));
        }
        const int end = GetWindowTextLengthW(field);
        SendMessageW(field, EM_SETSEL, end, end);
        SendMessageW(field, EM_REPLACESEL, FALSE, reinterpret_cast<LPARAM>((line + L"\r\n").c_str()));
        SendMessageW(field, EM_SCROLLCARET, 0, 0);
    }

    void fresh() {
        suggested = new_output(parent, fs::path(text(ctl(Demo))));
        SetWindowTextW(ctl(Output), suggested.c_str());
        const int end = GetWindowTextLengthW(ctl(Output));
        SendMessageW(ctl(Output), EM_SETSEL, end, end);
        SendMessageW(ctl(Output), EM_SCROLLCARET, 0, 0);
    }

    void start(std::string operation) {
        if (busy()) return;
        Options opt;
        opt.demo = text(ctl(Demo));
        if (_wcsicmp(opt.demo.extension().c_str(), L".dem") != 0 || !fs::is_regular_file(opt.demo))
            throw std::runtime_error("Choose an unpacked CS2 demo file ending in .dem.");
        opt.demo = fs::absolute(opt.demo);
        mode = opt.mode = std::move(operation);
        if (mode != "plan") {
            if (text(ctl(Output)).empty()) fresh();
            current = opt.out = fs::absolute(fs::path(text(ctl(Output)))).lexically_normal();
            if (current.filename().empty() || fs::exists(current))
                throw std::runtime_error("Choose a new output folder. Existing folders will be left intact.");
            parent = current.parent_path();
        }
        opt.rays = mode != "plan" && SendMessageW(ctl(Rays), BM_GETCHECK, 0, 0) == BST_CHECKED;
        opt.threads = threadCounts.at(static_cast<std::size_t>(SendMessageW(ctl(Threads), CB_GETCURSEL, 0, 0)));
        opt.log = [this](const std::string& s) {
            std::lock_guard<std::mutex> guard(lock);
            messages.push_back(s);
        };
        opt.cancelled = [this] { return stop.load(); };
        stop = false;
        finished = false;
        result = Json();
        failure.clear();
        const auto title = mode == "plan" ? L"Reading demo" : mode == "test" ? L"Running quick test" : L"Exporting views";
        status(title, opt.demo.filename().wstring());
        append(std::wstring(title) + L"   \u00b7   " + opt.demo.filename().wstring());
        worker = std::thread([this, opt = std::move(opt)] {
            try { result = run(opt); }
            catch (const std::exception& e) { failure = e.what(); }
            catch (...) { failure = "Unexpected export error."; }
            finished = true;
        });
        update_controls();
        SetFocus(ctl(Cancel));
    }

    void cancel() {
        if (!busy()) return;
        stop = true;
        EnableWindow(ctl(Cancel), FALSE);
        status(L"Stopping\u2026", L"Waiting for the active operation to close.");
    }

    void poll() {
        if (!busy()) return;
        const bool complete = finished.load();
        if (complete) worker.join();
        std::vector<std::string> batch;
        {
            std::lock_guard<std::mutex> guard(lock);
            batch.swap(messages);
        }
        for (const auto& entry : batch) append(display(entry));
        if (!complete) return;
        if (closing) { DestroyWindow(hwnd); return; }
        if (stop) {
            status(L"Cancelled", L"The operation was stopped.", muted);
            append(L"Cancelled");
        } else if (!failure.empty()) {
            status(L"Could not finish", display(failure), error);
            append(display(failure));
        } else {
            const auto info = summary(result, mode == "plan");
            const bool ok = result.value("complete", true);
            const auto title = !ok ? L"Partial results" : mode == "plan" ? L"Plan ready" :
                mode == "test" ? L"Quick test finished" : L"Export finished";
            status(title, info, ok ? accent : error);
            append(info);
            if (mode != "plan") {
                latest = current;
                append(L"Saved in " + latest.wstring());
            }
        }
        update_controls();
        SetFocus(ctl(Test));
        if (mode != "plan" && fs::exists(current)) fresh();
    }

    void command(int id, int event) {
        if (id == Cancel || id == IDCANCEL) { cancel(); return; }
        if (busy()) return;
        if (id == Demo && event == EN_KILLFOCUS && !text(ctl(Demo)).empty() &&
            (text(ctl(Output)).empty() || fs::path(text(ctl(Output))) == suggested)) fresh();
        if (event != BN_CLICKED) return;
        if (id == ChooseDemo) {
            const fs::path old(text(ctl(Demo)));
            const auto path = choose(hwnd, fs::is_regular_file(old) ? old.parent_path() : demo_folder(), false);
            if (!path.empty()) {
                SetWindowTextW(ctl(Demo), path.c_str());
                const int end = GetWindowTextLengthW(ctl(Demo));
                SendMessageW(ctl(Demo), EM_SETSEL, end, end);
                SendMessageW(ctl(Demo), EM_SCROLLCARET, 0, 0);
                fresh();
            }
        } else if (id == ChooseParent) {
            const auto path = choose(hwnd, fs::is_directory(parent) ? parent : documents(), true);
            if (!path.empty()) { parent = path; fresh(); }
        } else if (id == Open && !latest.empty()) {
            if (!fs::is_directory(latest) || reinterpret_cast<INT_PTR>(ShellExecuteW(
                    hwnd, L"open", latest.c_str(), nullptr, nullptr, SW_SHOWNORMAL)) <= 32)
                throw std::runtime_error("The export folder could not be opened.");
        } else if (id == Plan || id == IDOK) start("plan");
        else if (id == Test) start("test");
        else if (id == Full) start("full");
    }

    LRESULT message(UINT msg, WPARAM w, LPARAM l) {
        switch (msg) {
        case WM_CREATE: create(); return 0;
        case WM_SIZE: if (w != SIZE_MINIMIZED) layout(); return 0;
        case WM_ERASEBKGND: return 1;
        case WM_PAINT: paint(); return 0;
        case WM_DRAWITEM: draw_button(*reinterpret_cast<DRAWITEMSTRUCT*>(l)); return TRUE;
        case WM_CTLCOLOREDIT:
        case WM_CTLCOLORSTATIC:
        case WM_CTLCOLORBTN: {
            auto dc = reinterpret_cast<HDC>(w);
            auto field = reinterpret_cast<HWND>(l);
            const COLORREF bg = field == ctl(Log) || msg == WM_CTLCOLOREDIT ? white : paper;
            SetTextColor(dc, field == ctl(Details) ? muted : field == ctl(Status) ? statusColor : ink);
            SetBkColor(dc, bg);
            SetDCBrushColor(dc, bg);
            return reinterpret_cast<LRESULT>(GetStockObject(DC_BRUSH));
        }
        case WM_GETMINMAXINFO:
            reinterpret_cast<MINMAXINFO*>(l)->ptMinTrackSize = {px(688), px(552)};
            return 0;
        case WM_DPICHANGED: {
            dpi = HIWORD(w);
            fonts();
            auto rect = reinterpret_cast<RECT*>(l);
            SetWindowPos(hwnd, nullptr, rect->left, rect->top, rect->right - rect->left,
                         rect->bottom - rect->top, SWP_NOACTIVATE | SWP_NOZORDER);
            layout();
            return 0;
        }
        case WM_COMMAND: command(LOWORD(w), HIWORD(w)); return 0;
        case WM_TIMER: poll(); return 0;
        case WM_CLOSE:
            if (busy()) { closing = true; cancel(); ShowWindow(hwnd, SW_HIDE); }
            else DestroyWindow(hwnd);
            return 0;
        case WM_DESTROY: stop = true; PostQuitMessage(0); return 0;
        }
        return DefWindowProcW(hwnd, msg, w, l);
    }

    static LRESULT CALLBACK proc(HWND hwnd, UINT msg, WPARAM w, LPARAM l) {
        auto* self = reinterpret_cast<Window*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
        if (msg == WM_NCCREATE) {
            self = static_cast<Window*>(reinterpret_cast<CREATESTRUCTW*>(l)->lpCreateParams);
            self->hwnd = hwnd;
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(self));
        }
        if (!self) return DefWindowProcW(hwnd, msg, w, l);
        try { return self->message(msg, w, l); }
        catch (const std::exception& e) {
            if (msg == WM_CREATE) return -1;
            self->status(L"Check the selected paths", display(e.what()), error);
            self->append(display(e.what()));
            if (!self->busy()) self->update_controls();
            return 0;
        }
    }

public:
    ~Window() {
        stop = true;
        if (busy()) worker.join();
        reset_fonts();
    }

    int show() {
        auto dc = GetDC(nullptr);
        if (dc) { dpi = GetDeviceCaps(dc, LOGPIXELSY); ReleaseDC(nullptr, dc); }
        WNDCLASSW cls{};
        cls.hInstance = GetModuleHandleW(nullptr);
        cls.lpszClassName = windowClass;
        cls.hCursor = LoadCursorW(nullptr, IDC_ARROW);
        cls.hIcon = LoadIconW(cls.hInstance, MAKEINTRESOURCEW(1));
        if (!cls.hIcon) cls.hIcon = LoadIconW(nullptr, IDI_APPLICATION);
        cls.lpfnWndProc = proc;
        if (!RegisterClassW(&cls)) throw std::runtime_error("Unable to register the retrolyze window.");
        RECT work{};
        SystemParametersInfoW(SPI_GETWORKAREA, 0, &work, 0);
        const int width = std::min<int>(px(860), work.right - work.left);
        const int height = std::min<int>(px(690), work.bottom - work.top);
        if (!CreateWindowExW(WS_EX_CONTROLPARENT, windowClass, L"retrolyze   \u00b7   CS2 demo exporter",
                             WS_OVERLAPPEDWINDOW | WS_CLIPCHILDREN, (work.left + work.right - width) / 2,
                             (work.top + work.bottom - height) / 2, width, height, nullptr, nullptr, cls.hInstance, this))
            throw std::runtime_error("Unable to create the retrolyze window.");
        ShowWindow(hwnd, SW_SHOWNORMAL);
        SetFocus(ctl(Demo));
        MSG msg{};
        while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
            if (IsDialogMessageW(hwnd, &msg)) continue;
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        return static_cast<int>(msg.wParam);
    }
};
} // namespace

int gui() {
    SetProcessDPIAware();
    INITCOMMONCONTROLSEX controls{sizeof(controls), ICC_STANDARD_CLASSES | ICC_PROGRESS_CLASS};
    InitCommonControlsEx(&controls);
    const HRESULT hr = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);
    struct Cleanup {
        bool initialized;
        ~Cleanup() { if (initialized) CoUninitialize(); }
    } cleanup{SUCCEEDED(hr)};
    return Window().show();
}
} // namespace rc
