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
    internal const uint CommandRingSize = 16u;

    internal static unsafe void ValidateLayout()
    {
        int size = Marshal.SizeOf<SharedVideoBlock>();
        if (size != TotalBytes)
            throw new InvalidOperationException($"SharedVideoBlock size mismatch: expected {TotalBytes}, got {size}.");

        SharedVideoBlock b = default;
        byte* p = (byte*)&b;
        RequireOffset(nameof(b.CommandSeq), (byte*)&b.CommandSeq - p, 64);
        RequireOffset(nameof(b.CommandRing), b.CommandRing - p, 72);
        RequireOffset(nameof(b.Ue5Pid), (byte*)&b.Ue5Pid - p, 96);
        RequireOffset(nameof(b.ActiveLightingPreset), &b.ActiveLightingPreset - p, 144);
        RequireOffset(nameof(b.ActiveWeatherPreset), &b.ActiveWeatherPreset - p, 145);
        RequireOffset(nameof(b.EffectiveLightingMode), &b.EffectiveLightingMode - p, 146);
        RequireOffset(nameof(b.EffectiveWeatherMode), &b.EffectiveWeatherMode - p, 147);
        RequireOffset(nameof(b.CamOverrideValid), (byte*)&b.CamOverrideValid - p, 160);
        RequireOffset(nameof(b.CamSeq), (byte*)&b.CamSeq - p, 196);
        RequireOffset(nameof(b.CamControls), &b.CamControls - p, 224);
        RequireOffset(nameof(b.ViewHeight), b.ViewHeight - p, 228);
        RequireOffset(nameof(b.ViewZoom), b.ViewZoom - p, 234);
    }

    // Offsets must match the static_asserts in FM27SharedVideoSchema.h.
    private static void RequireOffset(string field, long actual, long expected)
    {
        if (actual != expected)
            throw new InvalidOperationException($"SharedVideoBlock.{field} offset mismatch: expected {expected}, got {actual}.");
    }
}

internal static class SharedVideoCommandId
{
    internal const uint None = 0u;
    internal const uint CycleCameraMode = 1u;
    internal const uint ToggleOfficials = 2u;
    internal const uint CycleLighting = 3u;
    internal const uint CycleWeather = 4u;
    internal const uint ResetFreeCamera = 5u;
    internal const uint PreviousPlayer = 6u; // player camera
    internal const uint NextPlayer = 7u;
    internal const uint Replay = 8u; // starts and ends the replay of the last half minute
    internal const uint ReplayPlayPause = 9u;
    internal const uint ReplayStepBack = 10u;
    internal const uint ReplayStepForward = 11u;
    internal const uint ReplaySlower = 12u;
    internal const uint ReplayFaster = 13u;
    internal const uint ReplayHideBar = 14u;
    internal const uint ReplayPhoto = 15u; // photo mode on and off
    internal const uint ReplayNextSetting = 16u;
    internal const uint ReplayPreviousSetting = 17u;
    internal const uint ReplaySavePicture = 18u;
    internal const uint ReplayResetPhoto = 19u;
    internal const uint TacticLines = 20u; // the next set of lines on the grass, or none
    internal const uint DronePicture = 21u; // the small picture from above: after the ball, whole pitch, none
}

// Buttons of the free camera that are held down in the panel.
[Flags]
internal enum FreeCamButtons : ushort
{
    None = 0,
    Forward = 1 << 0,
    Back = 1 << 1,
    Left = 1 << 2,
    Right = 1 << 3,
    Up = 1 << 4,
    Down = 1 << 5,
    LookUp = 1 << 6,
    LookDown = 1 << 7,
    LookLeft = 1 << 8,
    LookRight = 1 << 9,
    ZoomIn = 1 << 10,
    ZoomOut = 1 << 11,
    WindBack = 1 << 12, // replay
    WindForward = 1 << 13,
    ValueUp = 1 << 14, // photo mode
    ValueDown = 1 << 15,
}

internal static class SharedVideoUe5Flags
{
    internal const uint OfficialsOn = 1u << 0;
    internal const uint Exporting = 1u << 1;
    internal const uint Idling = 1u << 2;
    internal const uint Replaying = 1u << 3;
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
    public fixed byte CommandRing[16]; // id of command N at [N % 16], so commands sent within one UE5 tick are all kept
    public fixed byte FmReserved[8];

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
    public byte ActiveLightingPreset;
    public byte ActiveWeatherPreset;
    public byte EffectiveLightingMode;
    public byte EffectiveWeatherMode;
    public fixed byte Ue5Reserved[12];

    // Reverse camera sync (64 B @ offset 160)
    public uint CamOverrideValid;
    public fixed float CamPos[3];
    public fixed float CamRot[4];
    public float CamVertFovDeg;
    public uint CamSeq;
    public fixed byte CamReserved[24];

    // Camera controls, FM27 -> UE5 (16 B @ offset 224)
    public byte CamControls;            // 1 when this plugin has the camera panel
    public byte FreeCamSpeed;           // 1 slow, 2 normal, 3 fast
    public ushort FreeCamButtons;       // held right now
    public fixed byte ViewHeight[6];    // by camera mode, 0 to 20, 10 = the view's own height
    public fixed byte ViewZoom[6];      // by camera mode, 0 to 20, 10 = the view's own zoom

    // Padding to 4096 B
    public fixed byte Padding[4096 - 240];
}
