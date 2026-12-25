#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>

/**
 * Decides when each match frame is drawn, so that the match runs evenly.
 *
 * FM27 sends a frame for every picture it draws, but not at even times: 14 to 20 ms apart when it runs alone, 16 or 31 ms when both
 * programs share the graphics card. The match clock in the frames is even. So the arrival times are evened out along the match clock,
 * and the picture runs behind them by a little more than the longest usual gap of the last second.
 *
 * All times are in seconds. "Sent" is the writer's own clock, "now" is ours; only their difference is used. No engine types, so that
 * the tests run without the engine.
 */
class FFM27FramePacer
{
public:
	void Reset() { *this = FFM27FramePacer(); }

	/** Every frame once, in order, as soon as it is seen. */
	void Observe(uint64_t Seq, double SentSec, double MatchSec, double NowSec)
	{
		if (Newest != 0 && Seq <= Newest)
		{
			return;
		}
		const double Offset = NowSec - SentSec;
		if (Newest == 0 || std::fabs(Offset - ClockOffset) > MaxClockJumpSec)
		{
			ClockOffset = Offset;
		}
		else
		{
			// The frame that was seen soonest after it was sent is closest to the truth. The slow rise follows clocks that drift.
			ClockOffset = std::min(Offset, ClockOffset + 1.0e-5);
		}

		FFrame Frame;
		Frame.Seq = Seq;
		Frame.SentSec = SentSec;
		Frame.MatchSec = MatchSec;
		Frame.EvenSec = SentSec;
		Frame.StepSec = 0.0;
		if (Newest != 0 && Seq == Newest + 1)
		{
			const FFrame& Last = At(Newest);
			const double Sent = SentSec - Last.SentSec;
			const double Match = MatchSec - Last.MatchSec;
			// A break, a cut or a match that stands still says nothing about the pace. The sent time is all there is then.
			const bool bPlays = Sent > 1.0e-4 && Sent < LongestStepSec && Match > 1.0e-4 && Match < LongestStepSec;
			if (bPlays)
			{
				UpdateRate(Sent, Match);
				const double Expected = Last.EvenSec + Match / Rate;
				const double Error = SentSec - Expected;
				Frame.EvenSec = Expected + std::clamp(Error * FollowSent, -LongestStepSec, LongestStepSec);
				// Never far from the real time, or a frame would be wanted before it is there.
				Frame.EvenSec = std::clamp(Frame.EvenSec, SentSec - MaxEvenShiftSec, SentSec + MaxEvenShiftSec);
			}
			else
			{
				RateFrames = 0;
			}
			Frame.EvenSec = std::max(Frame.EvenSec, Last.EvenSec + 1.0e-4);
			Frame.StepSec = Sent < LongestStepSec ? std::max(SentSec - Last.EvenSec, 0.0) : 0.0;
		}
		At(Seq) = Frame;
		Newest = Seq;
	}

	/** The frame the picture moves towards now: the first one after LastDrawn, or a later one if its turn has come. LastDrawn if none. */
	uint64_t Choose(uint64_t LastDrawn, double NowSec)
	{
		if (Newest == 0 || Newest <= LastDrawn)
		{
			return LastDrawn;
		}
		UpdateDelay(NowSec);
		const uint64_t Oldest = Newest >= Kept ? Newest - Kept + 1 : 1;
		if (LastDrawn < Oldest || At(LastDrawn).Seq != LastDrawn)
		{
			return Newest;	// the start, or everything in between was missed
		}
		const double Shown = ShownSec(NowSec);
		uint64_t Wanted = LastDrawn;
		// The way from one frame to the next is drawn as soon as the picture has reached the first of the two.
		while (Wanted < Newest && At(Wanted).Seq == Wanted && At(Wanted).EvenSec <= Shown)
		{
			++Wanted;
		}
		return At(Wanted).Seq == Wanted ? Wanted : Newest;
	}

	/** How far the picture has come from frame From to frame To, 0 to 1. */
	double Blend(uint64_t From, uint64_t To, double NowSec) const
	{
		if (From == 0 || To <= From || At(To).Seq != To || At(From).Seq != From)
		{
			return 1.0;
		}
		const double Start = At(From).EvenSec;
		// After a break the picture must not creep through the whole pause.
		const double Length = std::min(At(To).EvenSec - Start, LongestStepSec);
		return std::clamp((ShownSec(NowSec) - (At(To).EvenSec - Length)) / std::max(Length, 1.0e-4), 0.0, 1.0);
	}

	/** When the picture reaches a frame, in our clock. */
	double DrawnAtSec(uint64_t Seq, double NowSec) const
	{
		return Seq != 0 && At(Seq).Seq == Seq ? At(Seq).EvenSec + ClockOffset + DelaySec : NowSec;
	}

	double GetDelaySec() const { return DelaySec; }
	double GetRate() const { return Rate; }
	uint64_t GetNewest() const { return Newest; }

private:
	struct FFrame
	{
		uint64_t Seq = 0;
		double SentSec = 0.0;
		double MatchSec = 0.0;
		double EvenSec = 0.0;	// the sent time without its unevenness
		double StepSec = 0.0;	// how long the picture had to wait for this frame
	};

	static constexpr uint64_t Kept = 64;	// about a second
	static constexpr double LongestStepSec = 0.25;
	static constexpr double MaxClockJumpSec = 0.5;
	static constexpr double MaxEvenShiftSec = 0.025;
	static constexpr double FollowSent = 0.1;
	static constexpr double SpareSec = 0.002;
	static constexpr double MaxDelaySec = 0.12;

	const FFrame& At(uint64_t Seq) const { return Frames[Seq % Kept]; }
	FFrame& At(uint64_t Seq) { return Frames[Seq % Kept]; }

	double ShownSec(double NowSec) const { return NowSec - ClockOffset - DelaySec; }

	// Match seconds per real second: 1, or something else in slow motion and at another match speed.
	void UpdateRate(double Sent, double Match)
	{
		const double Now = Match / Sent;
		// Three frames in a row that are far off the known pace are a new pace, not a late frame.
		OffPace = std::fabs(Now - Rate) > 0.2 * Rate ? OffPace + 1 : 0;
		OffSent = OffPace > 0 ? OffSent + Sent : 0.0;
		OffMatch = OffPace > 0 ? OffMatch + Match : 0.0;
		if (RateFrames == 0 || (OffPace >= 3 && std::fabs(OffMatch / OffSent - Rate) > 0.15 * Rate))
		{
			Rate = RateFrames == 0 ? (Now > 0.8 && Now < 1.25 ? 1.0 : Now) : OffMatch / OffSent;
			SumSent = 0.0;
			SumMatch = 0.0;
			OffPace = 0;
		}
		RateFrames = std::min(RateFrames + 1, 1000);
		SumSent = SumSent * 0.97 + Sent;
		SumMatch = SumMatch * 0.97 + Match;
		if (SumSent > 0.1)
		{
			Rate += 0.1 * (SumMatch / SumSent - Rate);
		}
		Rate = std::clamp(Rate, 0.02, 20.0);
	}

	void UpdateDelay(double NowSec)
	{
		// The second longest: a single hitch is over before a longer delay could hide it.
		double Longest = 0.0;
		double Second = 0.0;
		for (const FFrame& Frame : Frames)
		{
			const double Step = Frame.Seq + Kept > Newest ? Frame.StepSec : 0.0;
			Second = std::max(Second, std::min(Step, Longest));
			Longest = std::max(Longest, Step);
		}
		const double Wanted = std::min(Second + SpareSec, MaxDelaySec);
		const double Passed = LastDelaySec > 0.0 ? std::clamp(NowSec - LastDelaySec, 0.0, 0.1) : 1.0;
		LastDelaySec = NowSec;
		// Slowly, because every change of the delay is a change of speed in the picture: 8% slower or 2% faster at most.
		DelaySec += std::clamp(Wanted - DelaySec, -0.02 * Passed, (DelaySec <= 0.0 ? 1.0 : 0.08) * Passed);
	}

	FFrame Frames[Kept];
	uint64_t Newest = 0;
	double ClockOffset = 0.0;
	double DelaySec = 0.0;
	double LastDelaySec = 0.0;
	double Rate = 1.0;
	double SumSent = 0.0;
	double SumMatch = 0.0;
	double OffSent = 0.0;
	double OffMatch = 0.0;
	int RateFrames = 0;
	int OffPace = 0;
};
