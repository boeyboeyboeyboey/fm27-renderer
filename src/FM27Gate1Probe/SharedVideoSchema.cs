using System;
using System.Runtime.InteropServices;

namespace FM27Gate1Probe;

internal static class SharedVideoSchema
{
    internal const string MapName = @"Local\FM27_UE5_Video_v1";
    internal const string TexNamePrefix = @"Local\FM27_UE5_Tex_";
    internal const ulong MagicValue = 0x3144495637324D46UL; // "FM27VID1" little-endian
    internal const uint SchemaVersion = 1u;
    internal const uint MaxSlots = 3u;
    internal const int TotalBytes = 4096;

    internal static void ValidateLayout()
    {
        int size = Marshal.SizeOf<SharedVideoBlock>();
        if (size != TotalBytes)
            throw new InvalidOperationException($"SharedVideoBlock size mismatch: expected {TotalBytes}, got {size}.");
    }
}

internal static class SharedVideoCommandId
{
    internal const uint None = 0u;
    internal const uint CycleCameraMode = 1u;
    internal const uint ToggleOfficials = 2u;
    internal const uint CycleLighting = 3u;
    internal const uint CycleWeather = 4u;
}

[StructLayout(LayoutKind.Sequential, Pack = 1)]
internal unsafe struct SharedVideoBlock
{
    // Header (32 B @ offset 0)
    public ulong Magic;
    public uint Version;
    public uint TotalBytes;
    public uint SlotCount;
    public uint Reserved0;
    public ulong Reserved1;

    // FM27 -> UE5 (64 B @ offset 32)
    public uint FmPid;
    public uint ViewportVisible;
    public uint InjectionRequested;
    public uint DesiredWidth;
    public uint DesiredHeight;
    public uint Flags;
    public ulong FmHeartbeatMs;
    public uint CommandSeq;
    public uint CommandId;
    public fixed byte FmReserved[24];

    // UE5 -> FM27 (64 B @ offset 96)
    public uint Ue5Pid;
    public uint ActiveWidth;
    public uint ActiveHeight;
    public uint DxgiFormat;
    public uint Generation;
    public uint LatestSlot;
    public ulong FrameSeq;
    public ulong Ue5HeartbeatMs;
    public uint ActiveCameraMode;
    public uint Ue5StatusFlags;
    public fixed byte Ue5Reserved[16];

    // Reverse camera sync (64 B @ offset 160)
    public uint CamOverrideValid;
    public fixed float CamPos[3];
    public fixed float CamRot[4];
    public float CamVertFovDeg;
    public uint CamSeq;
    public fixed byte CamReserved[24];

    // Padding to 4096 B
    public fixed byte Padding[4096 - 224];
}
