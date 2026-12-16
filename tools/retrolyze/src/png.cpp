#include "native.hpp"
#include <wincodec.h>
#include <wrl/client.h>
#include <algorithm>
#include <stdexcept>

namespace rc {
namespace {
using Microsoft::WRL::ComPtr;
void ok(HRESULT code) {
    if (FAILED(code)) throw std::runtime_error("Windows PNG writer failed (" + std::to_string(code) + ")");
}

struct Factory {
    ComPtr<IWICImagingFactory> value;
    Factory() {
        ok(CoInitializeEx(nullptr,COINIT_MULTITHREADED));
        const auto status = CoCreateInstance(CLSID_WICImagingFactory,nullptr,CLSCTX_INPROC_SERVER,
                                             IID_PPV_ARGS(value.GetAddressOf()));
        if (FAILED(status)) {
            CoUninitialize();
            ok(status);
        }
    }
    ~Factory() {
        value.Reset();
        CoUninitialize();
    }
};
} // namespace

void save_png(const fs::path& file, Plane& pixels) {
    thread_local Factory factory;
    ComPtr<IWICStream> stream;
    ComPtr<IWICBitmapEncoder> encoder;
    ComPtr<IWICBitmapFrameEncode> frame;
    ok(factory.value->CreateStream(&stream));
    ok(stream->InitializeFromFilename(file.c_str(),GENERIC_WRITE));
    ok(factory.value->CreateEncoder(GUID_ContainerFormatPng,nullptr,&encoder));
    ok(encoder->Initialize(stream.Get(),WICBitmapEncoderNoCache));
    ok(encoder->CreateNewFrame(&frame,nullptr));
    ok(frame->Initialize(nullptr));
    ok(frame->SetSize(pixels.width,pixels.height));
    const GUID wanted = pixels.channels == 4 ? GUID_WICPixelFormat32bppBGRA : GUID_WICPixelFormat24bppBGR;
    GUID fmt = wanted;
    ok(frame->SetPixelFormat(&fmt));
    if (fmt != wanted) throw std::runtime_error("Unsupported PNG pixel layout");
    for (size_t i = 0; i < pixels.data.size(); i += pixels.channels) std::swap(pixels.data[i],pixels.data[i+2]);
    ok(frame->WritePixels(pixels.height, pixels.width*pixels.channels, UINT(pixels.data.size()), pixels.data.data()));
    ok(frame->Commit());
    ok(encoder->Commit());
}
} // namespace rc
