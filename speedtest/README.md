# Bilibili query speed test

This directory contains a read-only staged benchmark for the same reaction and
comment query paths used by the monitor. It never writes the activity database
or sends notifications.

The benchmark fetches one topic-feed sample, then tests the same dynamics at
increasing worker counts. It stops escalation immediately on known risk-control
codes or messages, and also stops when the ordinary error rate reaches the
configured threshold.

Run the conservative default profile from the repository root:

```powershell
python speedtest/benchmark.py
```

Useful options:

```powershell
python speedtest/benchmark.py --concurrency 1,2,3,4 --samples 12 --cooldown 20
python speedtest/benchmark.py --concurrency 3,4,5,6 --per-credential-limit 3
python speedtest/benchmark.py --credential-count 1 --per-credential-limit 4
```

Important constraints:

- Run one benchmark instance at a time.
- Do not run an aggressive profile while the same credentials are under heavy
  production load.
- A clean short test is evidence that a setting worked during that interval;
  it is not proof that sustained operation can never trigger rate limiting.
- Prefer a production worker count one step below the first plateau or error
  stage, and keep the monitor's existing risk pause enabled.

Results are written to `speedtest/results/latest.json`. They contain only
aggregate timing, error classes/codes, anonymous credential slots, and a hash
of the sampled dynamic IDs.

## 2026-07-12 baseline

The local single-credential benchmark used the monitor's configured reaction,
comment, and sub-comment page budgets. Every stage reused the same topic-feed
sample and kept the configured 0.5 second request delay.

| Workers | Samples | Success | Dynamics/s | P95 latency | Risk signals |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 12 | 12/12 | 0.636 | 2.655 s | 0 |
| 2 | 12 | 12/12 | 1.172 | 2.636 s | 0 |
| 3 | 12 | 12/12 | 1.690 | 2.735 s | 0 |
| 4 | 24 | 24/24 | 1.859 | 2.952 s | 0 |
| 5 | 24 | 24/24 | 2.171 | 2.964 s | 0 |
| 6 | 24 | 24/24 | 2.566 | 2.948 s | 0 |
| 7 | 15 started | 12/15 | 2.842 | 2.683 s | 3 (`-352`) |

Seven concurrent probes crossed the observed risk-control boundary and the
benchmark stopped before testing eight. Do not treat six as proven safe for
indefinite sustained traffic: it is only the highest clean short stage in this
run. Five workers preserve one stage of safety margin and are the recommended
continuous setting for one credential. Six may be evaluated later as a short
active-session ceiling only after the account has cooled down and with the
automatic risk stop still enabled.
