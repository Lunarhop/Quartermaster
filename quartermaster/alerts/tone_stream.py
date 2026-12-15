"""A bounded, nonblocking raw audio pipe for consecutive CardputerZero alert sounds."""

import os
import subprocess
import wave


def samples(path, rate):
    """Read only a cached mono tone produced by the renderer."""
    with wave.open(str(path), "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, rate):
            raise ValueError("Unexpected tone format")
        return wav.readframes(wav.getnframes())


def command(player, gain, rate):
    if gain is None:
        return [player, "-q", "-t", "raw", "-f", "S16_LE", "-r", str(rate), "-c", "1", "-B", "100000"]
    return [player, "--raw", "--media-role=Notification", "--volume=%.3f" % gain,
            "--rate=%d" % rate, "--channels=1", "--format=s16", "--latency=80ms", "-"]


class Stream:
    """The audio worker is the only writer. A caller may stop the player between writes."""

    def __init__(self, popen, argv, rate, route, opened):
        import fcntl
        self.route, self.opened = route, opened
        self.rate = rate
        self.fading = False
        self.draining = False
        self.closed = False
        self.broken = False
        # One 4 KiB page is about 93 ms of mono PCM. Never queue a whole siren ahead of a key press.
        # Configure both ends before spawning. A failed setup must not leave a second player behind.
        read_fd, self.fd = os.pipe()
        try:
            try:
                fcntl.fcntl(self.fd, fcntl.F_SETPIPE_SZ, 4096)
                os.set_blocking(self.fd, False)
                self.child = popen(argv, stdin=read_fd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   start_new_session=True)
            finally:
                os.close(read_fd)
        except BaseException:
            self.close()
            raise
        self.remaining = memoryview(b"")

    def begin(self, pcm, first=False):
        # Give the audio server a short silent lead-in only when opening a new stream.
        if first:
            pcm = bytes(int(self.rate * 0.055) * 2) + pcm
        self.remaining = memoryview(pcm)
        self.fading = False

    def feed(self, replace=False):
        """Return True once this clip has been written. Fade the unplayed part on a preview change."""
        if self.closed:
            return False
        if replace and not self.draining and not self.fading and self.remaining:
            import numpy as np
            n = min(len(self.remaining) // 2, int(self.rate * 0.012))
            tail = np.frombuffer(self.remaining, dtype="<i2", count=n)
            self.remaining = memoryview((tail * np.linspace(1, 0, n)).astype("<i2").tobytes())
            self.fading = True
        if self.remaining:
            try:
                n = os.write(self.fd, self.remaining)
            except BlockingIOError:
                return False
            except OSError:
                self.broken = True
                self.close()
                return False
            self.remaining = self.remaining[n:]
        if self.draining and not self.remaining:
            self.close()
            return False
        return not self.remaining

    def finish(self):
        """Pad only the final PipeWire buffer. Closing at the last note can truncate its fade."""
        if self.route is None:
            self.close()
        else:
            self.draining = True
            self.remaining = memoryview(bytes(int(self.rate * 0.080) * 2))
            self.feed()

    def close(self):
        if not self.closed:
            self.closed = True
            try:
                os.close(self.fd)
            except OSError:
                pass
