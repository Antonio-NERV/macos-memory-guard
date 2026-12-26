"""Opt-in, bounded macOS observation. No signals, jobs or process enumeration."""

import argparse
from dataclasses import asdict
import json
import sys
import time

import memory_guard as policy

MIB = 1 << 20


def decode(words, page_size, level, elapsed_ms, work_mib=0):
    """Decode the 64-bit Darwin VM statistics prefix as little-endian words."""
    if len(words) < 36 or page_size <= 0:
        return policy.Sample(elapsed_ms, "unknown", None, None, None)
    # Speculative pages may also be file-backed. Exclude them from free pages.
    pages = max(0, words[0] - words[23]) + words[34]
    written = words[30] | (words[31] << 32)
    label = {1: "normal", 2: "warning", 4: "critical"}.get(level, "unknown")
    return policy.Sample(elapsed_ms, label, pages * page_size // MIB,
                         written * page_size // MIB, work_mib)


class _Darwin:
    """Resolve read-only counters only when a live run has been requested."""

    def __init__(self):
        if sys.platform != "darwin" or sys.byteorder != "little":
            raise RuntimeError("live mode requires little-endian macOS")
        import ctypes as c
        import os

        if c.sizeof(c.c_void_p) != 8:
            raise RuntimeError("64-bit macOS required")
        self.c = c
        self.lib = lib = c.CDLL(None)
        u32 = c.c_uint32
        lib.sysctlbyname.argtypes = [c.c_char_p, c.c_void_p, c.POINTER(c.c_size_t),
                                     c.c_void_p, c.c_size_t]
        lib.sysctlbyname.restype = c.c_int
        lib.mach_host_self.argtypes = []
        lib.mach_host_self.restype = u32
        lib.host_statistics64.argtypes = [u32, c.c_int, c.POINTER(u32), c.POINTER(u32)]
        lib.host_statistics64.restype = c.c_int
        lib.mach_port_deallocate.argtypes = [u32, u32]
        lib.mach_port_deallocate.restype = c.c_int
        self.task = u32.in_dll(lib, "mach_task_self_").value
        self.page = os.sysconf("SC_PAGE_SIZE")
        self.total = self._value(b"hw.memsize", c.c_uint64) // MIB
        if self.total < 24 or self.page <= 0:
            raise RuntimeError("memory counters unavailable")
        self.host = lib.mach_host_self()
        if not self.host:
            raise RuntimeError("host statistics unavailable")

    def _value(self, name, kind):
        c = self.c
        value = kind()
        size = c.c_size_t(c.sizeof(value))
        rc = self.lib.sysctlbyname(name, c.byref(value), c.byref(size), None, 0)
        return value.value if rc == 0 and size.value == c.sizeof(value) else 0

    def read(self, t_ms):
        c = self.c
        level = self._value(b"kern.memorystatus_vm_pressure_level", c.c_int)
        data = (c.c_uint32 * 128)()
        count = c.c_uint32(len(data))
        # HOST_VM_INFO64 = 4. Ignore unrecognized or unavailable layouts.
        status = self.lib.host_statistics64(self.host, 4, data, c.byref(count))
        if status or not 36 <= count.value <= len(data):
            return policy.Sample(t_ms, "unknown", None, None, None)
        return decode(data[:count.value], self.page, level, t_ms)

    def close(self):
        if self.host:
            self.lib.mach_port_deallocate(self.task, self.host)
            self.host = 0


def observe(reader, count, clock=time.monotonic_ns, sleep=time.sleep):
    """Consume only the supplied reader. This function never instantiates one."""
    guard = policy.Guard(reader.total)
    start = clock()
    for i in range(count):
        if i:
            sleep(0.2)
        elapsed = (clock() - start) // 1_000_000
        yield guard.step(reader.read(elapsed))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="read system memory counters")
    parser.add_argument("--samples", type=int, help="1 to 300 observations, default 10")
    args = parser.parse_args(argv)
    if not args.live:
        if args.samples is not None:
            parser.error("--samples requires --live")
        return policy.main([])
    count = 10 if args.samples is None else args.samples
    if not 1 <= count <= 300:
        parser.error("--samples must be between 1 and 300")
    try:
        reader = _Darwin()
        try:
            for recommendation in observe(reader, count):
                print(json.dumps(asdict(recommendation), separators=(",", ":")), flush=True)
        finally:
            reader.close()
    except (AttributeError, OSError, RuntimeError, ValueError):
        parser.error("macOS memory sampling unavailable; no action taken")


if __name__ == "__main__":
    main()
