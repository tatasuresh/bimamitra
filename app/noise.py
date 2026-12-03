"""Adaptive noise gate for the microphone stream (PCM16, 16 kHz).
Between words it sends silence instead of road noise, so Gemini can tell when the customer stopped speaking."""
from collections import deque

import numpy as np

FRAME = 640                 # 40 ms
BYTES = FRAME * 2


class NoiseGate:
    def __init__(self, ratio: float = 1.55, close_ratio: float = 1.3, hang: int = 10, pre: int = 9, need: int = 5):
        self.ratio, self.close_ratio, self.hang, self.need = ratio, close_ratio, hang, need
        self.hist, self.pre = deque(maxlen=100), deque(maxlen=pre)   # 4 s of loudness, 360 ms of pre-roll
        self.buf, self.left, self.run = b"", 0, 0

    def feed(self, data: bytes) -> bytes:
        self.buf += data
        out = []
        while len(self.buf) >= BYTES:
            frame, self.buf = self.buf[:BYTES], self.buf[BYTES:]
            out.append(self._frame(frame))
        return b"".join(out)

    def _frame(self, frame: bytes) -> bytes:
        x = np.frombuffer(frame, dtype=np.int16).astype(np.float32)
        rms = float(np.sqrt(np.mean(x * x))) + 1.0
        self.hist.append(rms)
        floor = max(float(np.percentile(self.hist, 25)), 40.0)   # speech has gaps, so the quiet quarter is the noise
        if self.left:                                             # open: lower bar to stay open
            self.left = self.hang if rms > floor * self.close_ratio else self.left - 1
            return frame
        self.run = self.run + 1 if rms > floor * self.ratio else 0
        if self.run >= self.need:                                 # 200 ms of energy, not a click or short horn
            self.left, self.run = self.hang, 0
            out = b"".join(self.pre) + frame
            self.pre.clear()
            return out
        self.pre.append(frame)
        return bytes(BYTES)
