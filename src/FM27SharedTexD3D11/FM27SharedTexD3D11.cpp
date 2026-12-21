#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <d3d11_1.h>
#include <dxgi1_2.h>
#include <stdint.h>
#include <mutex>

#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "dxgi.lib")

namespace
{
	constexpr int kMaxSlots = 4;

	struct SharedSlot
	{
		ID3D11Texture2D* Texture = nullptr;
		ID3D11ShaderResourceView* Srv = nullptr;
		uint32_t Width = 0;
		uint32_t Height = 0;
		uint32_t Format = 0;
	};

	std::mutex g_Mutex;
	ID3D11Device* g_Device = nullptr;
	ID3D11Device1* g_Device1 = nullptr;
	SharedSlot g_Slots[kMaxSlots]{};
	HRESULT g_LastHResult = S_OK;

	DXGI_FORMAT ResolveSrvFormat(DXGI_FORMAT descFormat, uint32_t expectedFormat)
	{
		switch (descFormat)
		{
		case DXGI_FORMAT_B8G8R8A8_TYPELESS:
			return DXGI_FORMAT_B8G8R8A8_UNORM;
		case DXGI_FORMAT_R8G8B8A8_TYPELESS:
			return DXGI_FORMAT_R8G8B8A8_UNORM;
		case DXGI_FORMAT_R10G10B10A2_TYPELESS:
			return DXGI_FORMAT_R10G10B10A2_UNORM;
		default:
			break;
		}
		if (descFormat != DXGI_FORMAT_UNKNOWN)
		{
			return descFormat;
		}
		return static_cast<DXGI_FORMAT>(expectedFormat);
	}

	void ReleaseSlotLocked(int slotIndex)
	{
		if (slotIndex < 0 || slotIndex >= kMaxSlots)
		{
			return;
		}
		SharedSlot& slot = g_Slots[slotIndex];
		if (slot.Srv)
		{
			slot.Srv->Release();
			slot.Srv = nullptr;
		}
		if (slot.Texture)
		{
			slot.Texture->Release();
			slot.Texture = nullptr;
		}
		slot.Width = 0;
		slot.Height = 0;
		slot.Format = 0;
	}
}

extern "C" __declspec(dllexport) int FM27Tex_GetLastHResult()
{
	std::lock_guard<std::mutex> lock(g_Mutex);
	return static_cast<int>(g_LastHResult);
}

extern "C" __declspec(dllexport) int FM27Tex_InitFromUnitySrv(void* unitySrvPtr)
{
	std::lock_guard<std::mutex> lock(g_Mutex);
	g_LastHResult = S_OK;

	if (!unitySrvPtr)
	{
		g_LastHResult = E_POINTER;
		return -1;
	}

	if (g_Device1)
	{
		return 0;
	}

	ID3D11ShaderResourceView* srv = reinterpret_cast<ID3D11ShaderResourceView*>(unitySrvPtr);
	ID3D11Device* dev = nullptr;
	srv->GetDevice(&dev);
	if (!dev)
	{
		g_LastHResult = E_FAIL;
		return -2;
	}

	ID3D11Device1* dev1 = nullptr;
	HRESULT hr = dev->QueryInterface(__uuidof(ID3D11Device1), reinterpret_cast<void**>(&dev1));
	if (FAILED(hr) || !dev1)
	{
		g_LastHResult = hr;
		dev->Release();
		return -3;
	}

	g_Device = dev;
	g_Device1 = dev1;
	return 0;
}

extern "C" __declspec(dllexport) int FM27Tex_OpenSlot(
	int slotIndex,
	const wchar_t* ntSharedName,
	uint32_t expectedDxgiFormat,
	void** outSrvPtr,
	uint32_t* outWidth,
	uint32_t* outHeight,
	uint32_t* outActualFormat)
{
	std::lock_guard<std::mutex> lock(g_Mutex);
	g_LastHResult = S_OK;

	if (slotIndex < 0 || slotIndex >= kMaxSlots)
	{
		g_LastHResult = E_INVALIDARG;
		return -1;
	}
	if (!ntSharedName || !ntSharedName[0] || !outSrvPtr || !outWidth || !outHeight || !outActualFormat)
	{
		g_LastHResult = E_POINTER;
		return -2;
	}
	if (!g_Device1)
	{
		g_LastHResult = E_NOT_VALID_STATE;
		return -3;
	}

	ReleaseSlotLocked(slotIndex);

	ID3D11Texture2D* tex = nullptr;
	HRESULT hr = g_Device1->OpenSharedResourceByName(
		ntSharedName,
		DXGI_SHARED_RESOURCE_READ,
		__uuidof(ID3D11Texture2D),
		reinterpret_cast<void**>(&tex));
	if (FAILED(hr) || !tex)
	{
		g_LastHResult = hr;
		return -4;
	}

	D3D11_TEXTURE2D_DESC desc{};
	tex->GetDesc(&desc);

	D3D11_SHADER_RESOURCE_VIEW_DESC srvDesc{};
	srvDesc.Format = ResolveSrvFormat(desc.Format, expectedDxgiFormat);
	srvDesc.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
	srvDesc.Texture2D.MostDetailedMip = 0;
	srvDesc.Texture2D.MipLevels = desc.MipLevels > 0 ? desc.MipLevels : 1;

	ID3D11ShaderResourceView* srv = nullptr;
	hr = g_Device->CreateShaderResourceView(tex, &srvDesc, &srv);
	if (FAILED(hr) || !srv)
	{
		g_LastHResult = hr;
		tex->Release();
		return -5;
	}

	SharedSlot& slot = g_Slots[slotIndex];
	slot.Texture = tex;
	slot.Srv = srv;
	slot.Width = desc.Width;
	slot.Height = desc.Height;
	slot.Format = static_cast<uint32_t>(srvDesc.Format);

	*outSrvPtr = srv;
	*outWidth = slot.Width;
	*outHeight = slot.Height;
	*outActualFormat = slot.Format;
	return 0;
}

extern "C" __declspec(dllexport) void FM27Tex_ReleaseSlot(int slotIndex)
{
	std::lock_guard<std::mutex> lock(g_Mutex);
	ReleaseSlotLocked(slotIndex);
}

extern "C" __declspec(dllexport) void FM27Tex_Shutdown()
{
	std::lock_guard<std::mutex> lock(g_Mutex);
	for (int i = 0; i < kMaxSlots; ++i)
	{
		ReleaseSlotLocked(i);
	}
	if (g_Device1)
	{
		g_Device1->Release();
		g_Device1 = nullptr;
	}
	if (g_Device)
	{
		g_Device->Release();
		g_Device = nullptr;
	}
	g_LastHResult = S_OK;
}
