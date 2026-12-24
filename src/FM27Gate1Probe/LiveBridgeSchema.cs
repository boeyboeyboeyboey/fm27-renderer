using System;
using System.Runtime.InteropServices;
using System.Runtime.Versioning;

[assembly: SupportedOSPlatform("windows")]

namespace FM27Gate1Probe;

[Flags]
internal enum LiveStreamFlags : uint
{
    None = 0,
    MatchActive = 1u << 0,
    StreamingEnabled = 1u << 1,
    IsPaused = 1u << 2,
    IsReplay = 1u << 3,
    IsInTacticsMode = 1u << 4,
    IsCutscenePlaying = 1u << 5,
}

[Flags]
internal enum LiveFrameFlags : uint
{
    None = 0,
    BallValid = 1u << 0,
    BallVelValid = 1u << 1,
    CameraValid = 1u << 2,
    IsPaused = 1u << 3,
    IsReplay = 1u << 4,
    IsInTacticsMode = 1u << 5,
    IsCutscenePlaying = 1u << 6,
    CameraFromCinemachine = 1u << 7,
}

[Flags]
internal enum LiveEntityDescFlags : byte
{
    None = 0,
    IsGoalkeeper = 1 << 0,
    IsMale = 1 << 1,
    IsHumanoid86 = 1 << 2,
}

[Flags]
internal enum LiveEntityFrameFlags : uint
{
    None = 0,
    Valid = 1u << 0,
    OnPitch = 1u << 1,
    IsPlayer = 1u << 2,
    IsOfficial = 1u << 3,
}

[Flags]
internal enum LiveEntityAppearanceFlags : byte
{
    None = 0,
    HasAppearanceData = 1 << 0,
    IsRegenerated = 1 << 1,
    IsWearingHeadBandage = 1 << 2,
    IsWearingFaceMask = 1 << 3,
    IsWearingHijab = 1 << 4,
}

internal enum LiveEntityKindCode : byte
{
    Unknown = 0,
    Player = 1,
    Referee = 2,
    AssistantReferee = 3,
    Manager = 4,
    Other = 5,
}

internal enum LivePrecipitationType : byte
{
    None = 0,
    Drizzle = 1,
    Rain = 2,
    HeavyRain = 3,
    Snow = 4,
}

internal static unsafe class LiveBridgeSchema
{
    internal const string MapName = @"Local\FM27_LiveBridge_v2";
    internal const ulong MagicValue = 0x4556494C37324D46UL; // "FM27LIVE" little-endian
    internal const uint SchemaVersion = 2;
    internal const int HeaderBytes = 256;
    internal const int MetaOffset = 256;
    internal const int MetaBytes = 8192;
    internal const int RingOffset = 8448;
    internal const int SlotBytes = 51456;
    internal const int RingSlotCount = 8;
    internal const int MaxEntities = 50;
    internal const int BoneCount = 35;
    internal const int KitBytes = 80;
    internal const int EntityDescriptorBytes = 72;
    internal const int EntityAppearanceBytes = 64;
    internal const int EntityFrameBytes = 1024;
    internal const int TotalBytes = HeaderBytes + MetaBytes + (RingSlotCount * SlotBytes); // 420096

    // Exact 35 FM27 humanoid bones matching the 36-bone Manny body profile in src/fm27_to_ue5/bone_map.py
    // (the 36th Manny bone, spine_04, is synthesized in the receiver from Spine2 [4] and Spine3 [5]).
    internal static readonly ushort[] BoneIndices35 =
    {
        0, 1, 2, 3, 4, 5, 6, 7, 8,
        16, 17, 18, 19,
        45, 46, 47, 48,
        74, 75, 76, 77,
        80, 81, 82, 83,
        43, 44, 41, 42,
        72, 73, 70, 71,
        79, 85
    };

    internal static void ValidateLayout()
    {
        if (BoneIndices35.Length != BoneCount)
            throw new InvalidOperationException($"BoneIndices35 length {BoneIndices35.Length} != {BoneCount}");
        if (sizeof(GlobalHeader) != HeaderBytes)
            throw new InvalidOperationException($"GlobalHeader size {sizeof(GlobalHeader)} != {HeaderBytes}");
        if (sizeof(KitColorsBlock) != KitBytes)
            throw new InvalidOperationException($"KitColorsBlock size {sizeof(KitColorsBlock)} != {KitBytes}");
        if (sizeof(EntityDescriptor) != EntityDescriptorBytes)
            throw new InvalidOperationException($"EntityDescriptor size {sizeof(EntityDescriptor)} != {EntityDescriptorBytes}");
        if (sizeof(EntityAppearance) != EntityAppearanceBytes)
            throw new InvalidOperationException($"EntityAppearance size {sizeof(EntityAppearance)} != {EntityAppearanceBytes}");
        if (sizeof(MatchMetaBlock) != MetaBytes)
            throw new InvalidOperationException($"MatchMetaBlock size {sizeof(MatchMetaBlock)} != {MetaBytes}");
        if (sizeof(BallState) != 48)
            throw new InvalidOperationException($"BallState size {sizeof(BallState)} != 48");
        if (sizeof(CameraState) != 48)
            throw new InvalidOperationException($"CameraState size {sizeof(CameraState)} != 48");
        if (sizeof(EntityFrame) != EntityFrameBytes)
            throw new InvalidOperationException($"EntityFrame size {sizeof(EntityFrame)} != {EntityFrameBytes}");
        if (sizeof(FrameSlot) != SlotBytes)
            throw new InvalidOperationException($"FrameSlot size {sizeof(FrameSlot)} != {SlotBytes}");
        if (TotalBytes != 420096)
            throw new InvalidOperationException($"TotalBytes {TotalBytes} != 420096");
    }
}

[StructLayout(LayoutKind.Explicit, Size = 256)]
internal unsafe struct GlobalHeader
{
    [FieldOffset(0)] public ulong Magic;
    [FieldOffset(8)] public uint Version;
    [FieldOffset(12)] public uint HeaderBytes;
    [FieldOffset(16)] public uint MetaOffset;
    [FieldOffset(20)] public uint MetaBytes;
    [FieldOffset(24)] public uint RingOffset;
    [FieldOffset(28)] public uint SlotBytes;
    [FieldOffset(32)] public uint RingSlotCount;
    [FieldOffset(36)] public uint MaxEntities;
    [FieldOffset(40)] public uint BoneCount;
    [FieldOffset(44)] public uint WriterPid;
    [FieldOffset(48)] public ulong SessionId;
    [FieldOffset(56)] public uint MatchGeneration;
    [FieldOffset(60)] public uint StreamFlags;
    [FieldOffset(64)] public ulong WriteSeq;
    [FieldOffset(72)] public uint LatestSlotIndex;
    [FieldOffset(76)] public uint DroppedOrSkippedFrames;
    [FieldOffset(80)] public long LastHeartbeatMs;
    [FieldOffset(88)] public long TotalBytes;
    [FieldOffset(96)] public fixed byte Reserved[160];
}

[StructLayout(LayoutKind.Explicit, Size = 80)]
internal unsafe struct KitColorsBlock
{
    [FieldOffset(0)] public fixed float ShirtBg[4];
    [FieldOffset(16)] public fixed float ShirtFg[4];
    [FieldOffset(32)] public fixed float ShirtNumber[4];
    [FieldOffset(48)] public fixed float ShortsBg[4];
    [FieldOffset(64)] public fixed float SocksBg[4];
}

[StructLayout(LayoutKind.Explicit, Size = 72)]
internal unsafe struct EntityDescriptor
{
    [FieldOffset(0)] public int EntityIndex;
    [FieldOffset(4)] public int UniqueId;
    [FieldOffset(8)] public int TeamIndex;
    [FieldOffset(12)] public int ShirtNumber;
    [FieldOffset(16)] public byte Kind;
    [FieldOffset(17)] public byte Flags;
    [FieldOffset(18)] public ushort Pad;
    [FieldOffset(20)] public float HeightMetres;
    [FieldOffset(24)] public float HeightScale;
    [FieldOffset(28)] public float WeightKilograms;
    [FieldOffset(32)] public fixed byte ShirtNameUtf8[40];
}

[StructLayout(LayoutKind.Explicit, Size = 64)]
internal unsafe struct EntityAppearance
{
    [FieldOffset(0)] public byte AppearanceFlags;
    [FieldOffset(1)] public byte SkinTone;
    [FieldOffset(2)] public sbyte SkinToneIndex;
    [FieldOffset(3)] public byte Ethnicity;
    [FieldOffset(4)] public byte BodyType;
    [FieldOffset(5)] public sbyte GenderIndex;
    [FieldOffset(6)] public sbyte Age;
    [FieldOffset(7)] public byte HairLength;
    [FieldOffset(8)] public sbyte HairIndex;
    [FieldOffset(9)] public fixed byte HairColorRgb[3];
    [FieldOffset(12)] public fixed byte HairColorHsb[3];
    [FieldOffset(15)] public byte FacialHairLength;
    [FieldOffset(16)] public sbyte FacialHairIndex;
    [FieldOffset(17)] public fixed byte FacialHairColorHsb[3];
    [FieldOffset(20)] public fixed byte EyeColorHsb[3];
    [FieldOffset(23)] public sbyte FaceDetailIndex;
    [FieldOffset(24)] public float WeightMorph;
    [FieldOffset(28)] public float AgeMorph;
    [FieldOffset(32)] public fixed byte Reserved[32];
}

[StructLayout(LayoutKind.Explicit, Size = 8192)]
internal unsafe struct MatchMetaBlock
{
    [FieldOffset(0)] public ulong MetaSeq;
    [FieldOffset(8)] public uint MatchGeneration;
    [FieldOffset(12)] public uint EntityDescriptorCount;
    [FieldOffset(16)] public float PitchLength;
    [FieldOffset(20)] public float PitchWidth;
    [FieldOffset(24)] public float WetnessStrength;
    [FieldOffset(28)] public float FogDensity;
    [FieldOffset(32)] public float WindStrength;
    [FieldOffset(36)] public float TimeOfDay;
    [FieldOffset(40)] public int WeatherDay;
    [FieldOffset(44)] public int PitchPattern;
    [FieldOffset(48)] public KitColorsBlock HomeOutfield;
    [FieldOffset(128)] public KitColorsBlock HomeGoalkeeper;
    [FieldOffset(208)] public KitColorsBlock AwayOutfield;
    [FieldOffset(288)] public KitColorsBlock AwayGoalkeeper;
    [FieldOffset(368)] public int HomeTeamId;
    [FieldOffset(372)] public int AwayTeamId;
    [FieldOffset(376)] public fixed ushort BoneIndices[35];
    [FieldOffset(446)] public ushort Pad0;
    [FieldOffset(448)] public fixed byte EntitiesRaw[50 * 72];
    [FieldOffset(4048)] public int StadiumId;
    [FieldOffset(4052)] public sbyte HomeOutfieldKitType;
    [FieldOffset(4053)] public sbyte HomeGoalkeeperKitType;
    [FieldOffset(4054)] public sbyte AwayOutfieldKitType;
    [FieldOffset(4055)] public sbyte AwayGoalkeeperKitType;
    [FieldOffset(4056)] public byte PrecipitationType;
    [FieldOffset(4057)] public fixed byte WeatherPad[3];
    [FieldOffset(4060)] public float PrecipitationIntensity;
    [FieldOffset(4064)] public fixed byte Reserved[32];
    [FieldOffset(4096)] public fixed byte EntityAppearancesRaw[50 * 64];
    [FieldOffset(7296)] public uint ClimateValid;      // 1 = the next three come from the game
    [FieldOffset(7300)] public float TemperatureC;
    [FieldOffset(7304)] public float StadiumLatitude;
    [FieldOffset(7308)] public float StadiumLongitude;
    [FieldOffset(7312)] public uint PitchRatingValid;  // 1 = the next one comes from the game
    [FieldOffset(7316)] public float PitchConditionRating;   // 0 terrible .. 200 perfect
    [FieldOffset(7320)] public fixed byte MetaReserved2[872];
}

[StructLayout(LayoutKind.Explicit, Size = 48)]
internal unsafe struct BallState
{
    [FieldOffset(0)] public fixed float Pos[3];
    [FieldOffset(12)] public fixed float Rot[4];
    [FieldOffset(28)] public fixed float Vel[3];
    [FieldOffset(40)] public fixed byte Reserved[8];
}

[StructLayout(LayoutKind.Explicit, Size = 48)]
internal unsafe struct CameraState
{
    [FieldOffset(0)] public fixed float Pos[3];
    [FieldOffset(12)] public fixed float Rot[4];
    [FieldOffset(28)] public float VertFovDeg;
    [FieldOffset(32)] public float NearClip;
    [FieldOffset(36)] public float FarClip;
    [FieldOffset(40)] public float Aspect;
    [FieldOffset(44)] public uint Reserved;
}

[StructLayout(LayoutKind.Explicit, Size = 1024)]
internal unsafe struct EntityFrame
{
    [FieldOffset(0)] public uint EntityFlags;
    [FieldOffset(4)] public fixed float RootPos[3];
    [FieldOffset(16)] public fixed float RootRot[4];
    [FieldOffset(32)] public fixed float BonePos[105];
    [FieldOffset(452)] public fixed float BoneRot[140];
    [FieldOffset(1012)] public fixed byte Reserved[12];
}

[StructLayout(LayoutKind.Explicit, Size = 51456)]
internal unsafe struct FrameSlot
{
    [FieldOffset(0)] public ulong SlotSeq;
    [FieldOffset(8)] public ulong FrameSeq;
    [FieldOffset(16)] public long TimestampUs;
    [FieldOffset(24)] public uint MatchGeneration;
    [FieldOffset(28)] public float MatchTime;
    [FieldOffset(32)] public int TimeSlice;
    [FieldOffset(36)] public int ClockMinutes;
    [FieldOffset(40)] public int ClockSeconds;
    [FieldOffset(44)] public int InjuryTime;
    [FieldOffset(48)] public int MatchPeriod;
    [FieldOffset(52)] public int MatchStateFlags;
    [FieldOffset(56)] public int PlaybackMode;
    [FieldOffset(60)] public float PlaybackSpeed;
    [FieldOffset(64)] public sbyte HomeGoals;
    [FieldOffset(65)] public sbyte AwayGoals;
    [FieldOffset(66)] public ushort ActiveEntityCount;
    [FieldOffset(68)] public uint FrameFlags;
    [FieldOffset(72)] public ulong ActiveEntityMask;
    [FieldOffset(80)] public ulong OnPitchEntityMask;
    [FieldOffset(88)] public fixed byte HeaderReserved[40];
    [FieldOffset(128)] public BallState Ball;
    [FieldOffset(176)] public CameraState Camera;
    [FieldOffset(224)] public fixed byte EntitiesRaw[50 * 1024];
    [FieldOffset(51424)] public fixed byte TrailingPad[32];
}
