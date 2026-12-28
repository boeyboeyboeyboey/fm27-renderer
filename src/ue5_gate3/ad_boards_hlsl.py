"""What the advertising boards show between events, as HLSL for M_AdBoards (dots of light, changes every 30 s) and M_AdPrinted (printed, never changes).
Knows the rows of T_AdBoards (draw_ad_boards.py) and of the club's own picture (FM27LiveBridgeActor_AdBoards.cpp)."""
HOLD = 30           # seconds a plan stays, as in real rotations (SOURCES.md). 3600 / HOLD has to divide by 5 and 12, LedAnimTime starts again after an hour
CHANGE = 0.6        # seconds it takes to change
LEVEL = 0.62        # white board against sunlit or floodlit grass about 1.6, as in the photos, before 2.6
SHEET = 0.60        # the same for printed white
ROWS = 16           # in T_AdBoards, 128 of 2048 pixels each, one is about 15 m of board
FIRST, ADS = 2, 12  # advertisers in rows 2 to 13
SHORT = "{0, 1, 2, 3, 5, 6, 7, 9, 10, 11}"      # those that repeat after half a row

# Where on the boards: metres run to the right for somebody who looks at them, over the joints of the panels. The far side has 7 fields, an end 4,
# so that no message is cut off at a corner.
PLACE = """
        bool behindGoal = abs(WorldPos.x) > 5450.0;
        float half_ = behindGoal ? 3180.0 : 5100.0, fields = behindGoal ? 4.0 : 7.0;
        float along_ = half_ + (behindGoal ? (WorldPos.x < 0.0 ? -WorldPos.y : WorldPos.y) : -WorldPos.x);
        float fieldCm = 2.0 * half_ / fields;
        float down = saturate(UV.y);
"""

LIGHTS = PLACE + f"""
        float cm = max(length(float2(ddx(along_), ddy(along_))), length(float2(ddx(WorldPos.z), ddy(WorldPos.z))));       // how much of the board one pixel takes
        // Close up a board is made of dots 1 cm apart, each has one colour
        float near_ = 1.0 - smoothstep(0.22, 0.55, cm);
        float2 dot_ = frac(float2(along_, WorldPos.z)) - 0.5;
        float place = lerp(along_, floor(along_) + 0.5, near_), high = lerp(down, (floor(down * 96.0) + 0.5) / 96.0, near_);
        float2 gx = float2(ddx(along_) / fieldCm, ddx(down)), gy = float2(ddy(along_) / fieldCm, ddy(down));

        float slot = floor(LedTime / {HOLD}.0);
        float change = 1.0 - saturate(((slot + 1.0) * {HOLD}.0 - LedTime) / {CHANGE});
        change = change * change * (3.0 - 2.0 * change);
        uint way = uint(slot) % 3u;                 // the old message leaves upwards, or a wipe on every field at once, or a fade
        uint field = uint(clamp(place / fieldCm, 0.0, fields - 0.001));
        float3 shown[2];
        for (int k = 0; k < 2; ++k)
        {{
            uint n = uint(slot) + uint(k) + uint(BoardSeed);
            uint plan = n % 5u;                     // 0: the club all around, 1: one advertiser with the club in the middle, 3: another one on each field
            uint ad = (n * 5u + (plan == 3u ? field * 5u : 0u)) % {ADS}u;
            bool club = ClubKnown > 0.5 && (plan == 0u || (plan == 1u && !behindGoal && field == 3u));
            float h = high + (way == 0u ? (k == 0 ? change : change - 1.0) : 0.0);
            float x = frac(place / fieldCm), y = clamp(h, 0.06, 0.94);
            float3 own = Texture2DSampleGrad(ClubTex, ClubTexSampler, float2(x, (float(n / 5u % 2u) + y) * 0.5), gx * float2(1.0, 0.5), gy * float2(1.0, 0.5)).rgb;
            float3 bought = Texture2DSampleGrad(AdsTex, AdsTexSampler, float2(x, (float(ad + {FIRST}u) + y) / {ROWS}.0), gx * float2(1.0, 1.0 / {ROWS}.0), gy * float2(1.0, 1.0 / {ROWS}.0)).rgb;
            shown[k] = (club ? own : bought) * (h < 0.0 || h > 1.0 ? 0.0 : 1.0);
        }}
        float3 sponsor = way == 0u ? shown[0] + shown[1] : lerp(shown[0], shown[1], way == 1u ? step(frac(place / fieldCm), change) : change);

        float round_ = 1.9 * (1.0 - smoothstep(0.26, 0.46, length(dot_)));          // about as bright on average as without dots
        float joint = 1.0 - 0.75 * step(frac(along_ / 96.0), 0.006);
        sponsor *= {LEVEL} * lerp(1.0, round_ * joint, near_);
        // The code below multiplies with it: events and the place where the ball hits keep the dots and the brightness they always had
        float px = 0.86 + 0.14 * sin(UV.x * 260.0 * 3.14159) * sin(UV.y * 42.0 * 3.14159);
        if (EventMode < 0.5) {{ px = lerp(1.0, px, HitAge < 2.0 ? saturate(exp(-distance(WorldPos, HitPos) * 0.0085) * (1.0 - HitAge / 2.0) * 1.35) : 0.0); }}
"""

# In place of the banner that crept along. AdBoards 0 brings it back.
NORMAL = """
        float3 sponsor;
        float px;
        if (AdBoards < 0.5)
        {
            float2 scrollUV = float2(frac(UV.x - LedTime * 0.05), saturate(UV.y));
            sponsor = Texture2DSample(BannerTex, BannerTexSampler, scrollUV).rgb;
            px = 0.86 + 0.14 * sin(UV.x * 260.0 * 3.14159) * sin(UV.y * 42.0 * 3.14159);
        }
        else
        {
""" + LIGHTS.replace("float3 sponsor =", "sponsor =").replace("float px =", "px =") + """
        }
"""

# Boards of 7 to 8 m, bolted side by side, every fourth place a board twice as long for the club
PRINTED = PLACE + f"""
        if (UV.y > 1.02) {{ return float3(0.045, 0.047, 0.05); }}
        const uint shortOnes[10] = {SHORT};
        float2 gx = float2(ddx(along_) / fieldCm, ddx(down)), gy = float2(ddy(along_) / fieldCm, ddy(down));
        float u = along_ / fieldCm, y = clamp(down, 0.06, 0.94);
        uint field = uint(clamp(u, 0.0, fields - 0.001)) + (behindGoal ? (WorldPos.x < 0.0 ? 7u : 11u) : 0u);
        bool club = field % 4u == 1u && ClubKnown > 0.5;
        uint board = field * 2u + uint(frac(u) * 2.0);
        float x = club ? frac(u) : frac(u * 2.0) * 0.5;
        uint ad = shortOnes[(board * 3u + uint(BoardSeed)) % 10u];
        float3 own = Texture2DSampleGrad(ClubTex, ClubTexSampler, float2(x, (float(field / 4u % 2u) + y) * 0.5), gx * float2(1.0, 0.5), gy * float2(1.0, 0.5)).rgb;
        float3 bought = Texture2DSampleGrad(AdsTex, AdsTexSampler, float2(x, (float(ad + {FIRST}u) + y) / {ROWS}.0), gx * float2(1.0, 1.0 / {ROWS}.0), gy * float2(1.0, 1.0 / {ROWS}.0)).rgb;
        float3 col = lerp(0.03, {SHEET}, club ? own : bought);            // printed sheet: no real black, no full white
        // Rim of the sheet and the gap to the next one, never thinner than a pixel
        float across = club ? frac(u) : frac(u * 2.0);
        float edge = min(across, 1.0 - across) * fieldCm * (club ? 1.0 : 0.5), wide = max(0.8, 0.7 * length(float2(ddx(along_), ddy(along_))));
        col *= lerp(0.25, 1.0, smoothstep(0.4 * wide, 1.4 * wide, edge));
        return col * lerp(0.72, 1.0, smoothstep(1.0, 0.72, down));                  // splashed and dusty at the foot
"""
