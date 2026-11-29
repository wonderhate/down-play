#include <d2d1_1.h>
#include <d3d11.h>
#include <dcomp.h>
#include <dxgi1_2.h>
#include <wrl/client.h>

#include <cstdint>
#include <new>
#include <unordered_map>
#include <utility>
#include <vector>

using Microsoft::WRL::ComPtr;

struct SurfaceImage {
    const void *pixels;
    uint64_t key;
    int stride;
    int width;
    int height;
    int left;
    int top;
};

namespace {

constexpr auto format = DXGI_FORMAT_B8G8R8A8_UNORM;

void check(HRESULT status)
{
    if (FAILED(status))
        throw status;
}

template <typename Action>
HRESULT run(Action action) noexcept
{
    try {
        return action();
    } catch (HRESULT status) {
        return status;
    } catch (const std::bad_alloc &) {
        return E_OUTOFMEMORY;
    }
}

D2D1_BITMAP_PROPERTIES1 bitmapProperties(D2D1_BITMAP_OPTIONS options = D2D1_BITMAP_OPTIONS_NONE)
{
    return D2D1::BitmapProperties1(options, D2D1::PixelFormat(format, D2D1_ALPHA_MODE_PREMULTIPLIED),
                                  96.0f, 96.0f);
}

D2D1_RECT_F rectangle(int left, int top, int width, int height)
{
    return D2D1::RectF(static_cast<float>(left), static_cast<float>(top),
                       static_cast<float>(left + width), static_cast<float>(top + height));
}

struct Texture {
    ComPtr<ID2D1Bitmap1> bitmap;
    uint64_t key = 0;
    uint64_t lastUsed = 0;
};

class Surface {
public:
    explicit Surface(HWND hwnd)
    {
        check(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                                nullptr, 0, D3D11_SDK_VERSION, &device, nullptr, nullptr));
        ComPtr<IDXGIDevice1> dxgi;
        check(device.As(&dxgi));
        check(dxgi->SetMaximumFrameLatency(2));
        ComPtr<IDXGIAdapter> adapter;
        check(dxgi->GetAdapter(&adapter));
        check(adapter->GetParent(IID_PPV_ARGS(&factory)));

        ComPtr<ID2D1Factory1> drawingFactory;
        check(D2D1CreateFactory(D2D1_FACTORY_TYPE_SINGLE_THREADED, drawingFactory.GetAddressOf()));
        ComPtr<ID2D1Device> drawingDevice;
        check(drawingFactory->CreateDevice(dxgi.Get(), &drawingDevice));
        check(drawingDevice->CreateDeviceContext(D2D1_DEVICE_CONTEXT_OPTIONS_NONE, &drawing));
        drawing->SetUnitMode(D2D1_UNIT_MODE_PIXELS);

        check(DCompositionCreateDevice(dxgi.Get(), IID_PPV_ARGS(&composition)));
        check(composition->CreateTargetForHwnd(hwnd, TRUE, &target));
        check(composition->CreateVisual(&visual));
        check(composition->CreateEffectGroup(&effect));
        check(visual->SetEffect(effect.Get()));
    }

    ~Surface()
    {
        clear();
    }

    HRESULT clear()
    {
        if (!attached)
            return S_OK;
        attached = false;
        HRESULT status = target->SetRoot(nullptr);
        return FAILED(status) ? status : composition->Commit();
    }

    HRESULT render(int width, int height, int left, int top, const SurfaceImage *sprites, int count,
                   const SurfaceImage *mask, float opacity)
    {
        if (width != currentWidth || height != currentHeight)
            resize(width, height);
        if (left != currentLeft || top != currentTop || opacity != currentOpacity) {
            check(visual->SetOffsetX(static_cast<float>(left)));
            check(visual->SetOffsetY(static_cast<float>(top)));
            check(effect->SetOpacity(opacity));
            currentLeft = left;
            currentTop = top;
            currentOpacity = opacity;
            needsCommit = true;
        }
        ++frame;
        if (frame % 120 == 0) {
            for (auto item = textures.begin(); item != textures.end();) {
                if (frame - item->second.lastUsed > 120)
                    item = textures.erase(item);
                else
                    ++item;
            }
        }
        prepared.clear();
        for (int index = 0; index < count; ++index) {
            const auto &sprite = sprites[index];
            prepared.push_back(load(textures[sprite.key], sprite));
        }
        auto *cover = mask ? load(maskTexture, *mask) : nullptr;

        drawing->BeginDraw();
        drawing->Clear(D2D1::ColorF(0.0f, 0.0f, 0.0f, 0.0f));
        for (int index = 0; index < count; ++index) {
            const auto &sprite = sprites[index];
            auto dest = rectangle(sprite.left, sprite.top, sprite.width, sprite.height);
            drawing->DrawBitmap(prepared[index], dest, 1.0f, D2D1_INTERPOLATION_MODE_NEAREST_NEIGHBOR);
        }
        if (cover) {
            const auto origin = D2D1::Point2F(static_cast<float>(mask->left), static_cast<float>(mask->top));
            drawing->DrawImage(cover, &origin, nullptr, D2D1_INTERPOLATION_MODE_NEAREST_NEIGHBOR,
                               D2D1_COMPOSITE_MODE_DESTINATION_OUT);
        }
        check(drawing->EndDraw());

        HRESULT status = chain->Present(0, DXGI_PRESENT_DO_NOT_WAIT);
        if (status == DXGI_ERROR_WAS_STILL_DRAWING)
            return S_FALSE;
        check(status);
        if (!attached) {
            check(target->SetRoot(visual.Get()));
            attached = true;
            needsCommit = true;
        }
        if (needsCommit) {
            check(composition->Commit());
            needsCommit = false;
        }
        return S_OK;
    }

private:
    ID2D1Bitmap1 *load(Texture &texture, const SurfaceImage &image)
    {
        if (!texture.bitmap || texture.key != image.key) {
            texture.bitmap.Reset();
            check(drawing->CreateBitmap(D2D1::SizeU(image.width, image.height), image.pixels, image.stride,
                                        bitmapProperties(), &texture.bitmap));
            texture.key = image.key;
        }
        texture.lastUsed = frame;
        return texture.bitmap.Get();
    }

    void resize(int width, int height)
    {
        drawing->SetTarget(nullptr);
        DXGI_SWAP_CHAIN_DESC1 description{};
        description.Width = width;
        description.Height = height;
        description.Format = format;
        description.SampleDesc.Count = 1;
        description.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
        description.BufferCount = 3;
        description.Scaling = DXGI_SCALING_STRETCH;
        description.SwapEffect = DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL;
        description.AlphaMode = DXGI_ALPHA_MODE_PREMULTIPLIED;

        ComPtr<IDXGISwapChain1> next;
        check(factory->CreateSwapChainForComposition(device.Get(), &description, nullptr, &next));
        ComPtr<IDXGISurface> buffer;
        check(next->GetBuffer(0, IID_PPV_ARGS(&buffer)));
        ComPtr<ID2D1Bitmap1> output;
        check(drawing->CreateBitmapFromDxgiSurface(
            buffer.Get(), bitmapProperties(D2D1_BITMAP_OPTIONS_TARGET | D2D1_BITMAP_OPTIONS_CANNOT_DRAW), &output));
        drawing->SetTarget(output.Get());
        check(visual->SetContent(next.Get()));
        chain = std::move(next);
        currentWidth = width;
        currentHeight = height;
        needsCommit = true;
    }

    ComPtr<ID3D11Device> device;
    ComPtr<IDXGIFactory2> factory;
    ComPtr<ID2D1DeviceContext> drawing;
    ComPtr<IDCompositionDevice> composition;
    ComPtr<IDCompositionTarget> target;
    ComPtr<IDCompositionVisual> visual;
    ComPtr<IDCompositionEffectGroup> effect;
    ComPtr<IDXGISwapChain1> chain;
    std::unordered_map<uint64_t, Texture> textures;
    std::vector<ID2D1Bitmap1 *> prepared;
    Texture maskTexture;
    uint64_t frame = 0;
    int currentWidth = 0;
    int currentHeight = 0;
    int currentLeft = 0;
    int currentTop = 0;
    float currentOpacity = 1.0f;
    bool attached = false;
    bool needsCommit = false;
};

}

extern "C" __declspec(dllexport) HRESULT downplay_surface_create(HWND hwnd, Surface **surface) noexcept
{
    return run([&] {
        *surface = new Surface(hwnd);
        return S_OK;
    });
}

extern "C" __declspec(dllexport) HRESULT downplay_surface_render(
    Surface *surface, int width, int height, int left, int top,
    const SurfaceImage *sprites, int count, const SurfaceImage *mask, float opacity) noexcept
{
    return run([&] { return surface->render(width, height, left, top, sprites, count, mask, opacity); });
}

extern "C" __declspec(dllexport) HRESULT downplay_surface_clear(Surface *surface) noexcept
{
    return surface->clear();
}

extern "C" __declspec(dllexport) void downplay_surface_close(Surface *surface) noexcept
{
    delete surface;
}
