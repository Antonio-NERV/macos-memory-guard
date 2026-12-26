# macOS Memory Guard

**English** · [简体中文](README.zh-CN.md)

[v1.0.0](https://github.com/Antonio-NERV/macos-memory-guard/releases/tag/v1.0.0) · [DOI 10.5281/zenodo.25657160](https://doi.org/10.5281/zenodo.25657160) · [MIT](LICENSE) · [Cite](CITATION.cff) · [Checksums](SHA256SUMS)

When several offline jobs share a Mac, how could a scheduler defer the next chunk of work? This **offline policy simulator** turns an ordered sequence of memory estimates into advice. It is inspired by a local macOS workflow, rewritten for portable, synthetic testing. The default demo and replay never sample a machine. A separate opt-in macOS adapter reads system counters. Neither mode launches commands, sends signals, saves checkpoints or changes settings. It cannot prevent a crash.

## Try it

Python 3.9+ and the standard library suffice on any platform. Run in the project directory.

```sh
python3 -B memory_guard.py
python3 -B verify.py
```

The default demo uses seven invented samples for a hypothetical 24 GiB machine. It prints one JSON object per sample. At 100 ms the estimated margin falls from 4,200 to 2,800 MiB. A 200 ms projection crosses the 1,024 MiB floor, so the advice changes to `hold`. Advice returns to `resume` at 1,200 ms and reaches `checkpoint` at 2,500 ms. The tests use synthetic samples and mock input only.

## Optional macOS advice

`python3 -B macos_adapter.py` runs the same synthetic demo. To explicitly request a short, read-only observation on a compatible Mac, run the following command.

```sh
python3 -B macos_adapter.py --live --samples 10
```

The adapter accepts 1–300 samples with about 200 ms between them. It prints elapsed milliseconds, a recommendation and its reason to standard output. It reads memory size, page size, pressure level and aggregate VM statistics only. It never enumerates processes, measures a particular job or persists a log. No commands are accepted as input. The live input sets the workload field to zero. Only the system signals affect live advice, so workload budgets and checkpoint suggestions belong to replay mode.

**Verification scope.** The 64-bit little-endian Darwin adapter uses the HOST_VM_INFO64 prefix, subtracts speculative pages from free pages, adds file-backed pages and scales page counts to whole MiB. This estimate includes memory that might be slow to reclaim. Unknown pressure values or missing statistics defer work. Missing platform support can end the command with an error. OS interfaces may change. The conversion, bounded loop and opt-in behavior were tested with mock data. Live system calls and real workload effects have not been validated.

## Replay a series

Use one independent `Guard` per timeline. The model assumes each previous recommendation was followed. Here is a complete synthetic CSV example for a POSIX shell.

```sh
python3 -B memory_guard.py --stdin --total-mib 24576 <<'CSV'
t_ms,pressure,headroom_mib,swapout_mib,work_mib
0,normal,4200,700,500
100,normal,2800,700,1900
200,normal,2800,701,1900
1200,normal,2800,701,1900
CSV
```

| Column | Meaning |
|---|---|
| `t_ms` | Strictly increasing nonnegative elapsed milliseconds |
| `pressure` | Input label `normal`, `warning` or `critical` |
| `headroom_mib` | Estimated free plus reclaimable memory, at most total memory |
| `swapout_mib` | Cumulative swap writes, independent of current swap occupancy |
| `work_mib` | Estimated footprint of the one workload under consideration |

Use integer MiB, an exact header and at most 18 decimal digits per number. Missing or invalid measurements defer work and reset timing history. A gap over one second or falling swap counter breaks continuity. Malformed structure or invalid timestamps abort the replay. Discard partial output on error. Use only de-identified values. The script reads standard input only with `--stdin`.

## Interpret the recommendations

- `wait` defers admission. `proceed` allows a chunk. `hold` defers the next chunk. `resume` ends a hold. `checkpoint` suggests saving progress at a safe boundary while still deferring work. Every output includes the elapsed time and a reason.
- The floor is total MiB divided by 24. The startup margin is total MiB divided by 16. Both round up. A warning, critical pressure or margin below the floor defers work. At least 128 MiB of additional swap writes within the last second also defer work when headroom is below twice the startup margin.
- While running, project the larger of workload growth and headroom loss forward by 200 ms using an interval of at least 25 ms. Adding the two can count the same allocation twice.
- Following a hold, count healthy time from the first valid calm sample. Resume after one second if current headroom reaches the startup margin. Otherwise allow five seconds of calm above or at the floor. A new adverse observation restarts recovery.
- After admission, at least one second of continuous critical pressure with footprint at least half the floor suggests a checkpoint. An optional `--budget-mib` also suggests one at or above its threshold on valid samples. No hard limit is imposed.

The thresholds are examples. Paused work may retain memory. Estimates may overlap or lag, rapid spikes can be missed and simultaneous admissions may compete. This package provides no cross-job lock or automatic execution. Treat the output as guidance only. No real workload outcomes are claimed.

## Credit

Network Observatory · [Project](https://github.com/Antonio-NERV/macos-memory-guard). OpenAI Codex assisted with implementation, synthetic tests and bilingual documentation.
