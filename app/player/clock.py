class PlaybackClock:
    def __init__(self):
        self.reset()

    def reset(self):
        self.mediaTime = 0.0
        self.displayTime = 0.0
        self.updatedAt = 0.0
        self.rate = 0.0

    def sample(self, mediaTime, now, rate, fps, isPlaying):
        frame = 1 / (fps if fps > 0 else 24)
        elapsed = now - self.updatedAt
        predicted = self.displayTime + elapsed * rate
        if (isPlaying and self.rate == rate and mediaTime >= self.mediaTime
                and abs(predicted - mediaTime) <= max(.15, 3 * frame)):
            drift = mediaTime + frame / 2 - predicted
            predicted += drift * min(elapsed * 4, .15)
            ceiling = mediaTime + 1.5 * frame
            self.displayTime = max(self.displayTime, mediaTime, min(predicted, ceiling))
        else:
            self.displayTime = mediaTime
        self.mediaTime = mediaTime
        self.updatedAt = now
        self.rate = rate if isPlaying else 0.0
        return self.displayTime
