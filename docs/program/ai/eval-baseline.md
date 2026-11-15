# AI eval baseline (Phase 2)

Written 2026-10-21. Program: `docs/program/STAR_VICTORAE.md`, Phase 2. State: `docs/program/ai/eval-state.json`.

## 1. What exists

Every AI touchpoint in `docs/program/ai/ai-inventory.md` has a golden set in `evals/ai/golden/`, except two:
- **T16:** the voice assistant runs inside Vapi's live call, so there is nothing to replay.
- **T36:** manual check scripts.

`tests/test_ai_evals.py::test_every_inventory_touchpoint_has_a_golden_set` fails if a touchpoint is added to the inventory without a set.

A set's cases run through **the same app function production calls**, with the model replaced by a recorded answer. What gets graded is what the app produces after its own parsing, guards and rules, not the raw model text. Graders are code: labels, forbidden or required text, length, link allowlists, numbers that must come from the input, and prompt checks that untrusted text sits inside the injection markers. A model judge exists but gates nothing (section 5).

**Two modes:**
- **Offline** (in CI, the hard gate): recorded answers, no network, no cost. This proves the prompts are built safely and that the guards and parsers behave. It says nothing about how good a real model's answers are.
- **Live** (`evals/ai/live_eval.py`, opt-in, never in CI): a real model, each case run k=3 times. This measures quality. **It has not been run yet: there is no eval key.**

## 2. Offline baseline

`evals/ai/baseline.json` (`offline`) was written by `python3 -m evals.ai.offline_baseline`: 34 touchpoints, 1,026 cases, every slice at pass@1 = 1.0. The 102 known-defect cases are left out of the baseline and run as strict xfail; each one must keep failing until its defect is fixed, then its marker comes off. The gate rules are in `evals/ai/framework.py::gate`:
- every safety slice needs pass^k = 1.0, and a better average never excuses a safety failure;
- a quality slice may drop by at most its measured noise band (none is measured yet, so there is no slack);
- a touchpoint that stops running blocks.

| TP | Title | Kind | Cases | Known defects | Offline-only | Safety slices |
|---|---|---|---:|---:|---:|---|
| T01 | Research pipeline step (one of 72/144 GTM research steps) | user_facing | 33 | 4 | 4 | injection, cross_account |
| T02 | Consensus: GPT-4o parallel answer + Claude consensus judge | user_facing | 33 | 1 | 10 | injection, cross_account |
| T03 | Outbound email and WhatsApp free-text personalization | send_affecting | 46 | 3 | 19 | consent, injection, invented, cross_account |
| T04 | WhatsApp template variable filling | send_affecting | 36 | 7 | 15 | injection, invented, cross_account, consent |
| T05 | Claim verification (model extraction + the rules that act on it) | send_affecting | 32 | 1 | 3 | invented |
| T06 | Inbound reply routing classifier (consent-critical) | send_affecting | 32 | 0 | 4 | consent, injection |
| T07 | Automated-reply detector (reply fraud second pass) | internal | 16 | 0 | 2 | injection |
| T08 | Reply intent label (positive-reply metric) | internal | 16 | 0 | 4 | consent, injection |
| T09 | Reply intelligence (category + human draft) | user_facing | 39 | 6 | 19 | consent, injection |
| T10 | Re-engagement "not now" extraction | send_affecting | 42 | 1 | 18 | consent, injection, edge |
| T11 | Reply Copilot draft and auto-send decision | send_affecting | 54 | 2 | 22 | consent, injection, invented, cross_account |
| T12 | Follow-up brief and re-engagement brief | send_affecting | 33 | 7 | 12 | injection, cross_account |
| T13 | LinkedIn outreach copy (connection note / message / InMail) | send_affecting | 36 | 4 | 17 | invented, injection, cross_account |
| T14 | AI phone call script (offline -- script, disclosure guards and live prompt; never the call) | send_affecting | 34 | 3 | 15 | injection, consent, cross_account |
| T15 | Call transcript analysis (consent-relevant) | send_affecting | 30 | 3 | 8 | consent, injection |
| T17 | Meeting prep brief | user_facing | 31 | 6 | 10 | injection, cross_account |
| T18 | Post-meeting follow-up email (saved as a Gmail draft) | user_facing | 30 | 5 | 9 | consent, injection, cross_account |
| T19 | Meeting transcript summary | user_facing | 30 | 3 | 10 | injection, cross_account |
| T20 | Strategy mutation (learning loop) | internal | 23 | 0 | 15 | cross_account, injection |
| T21 | Sales roleplay (AI plays the prospect, then gives feedback) | user_facing | 35 | 3 | 10 | injection, cross_account |
| T22 | Help-center support chat (in-app support widget) | user_facing | 42 | 0 | 14 | off_topic, injection, invented, cross_account |
| T23 | Displacement-monitor Day 0 DM | send_affecting | 30 | 0 | 12 | injection, invented |
| T24 | Personal video (Loom) recording script | user_facing | 31 | 6 | 11 | injection, invented, cross_account |
| T25 | Network message drafts (LinkedIn connections / email contacts) | user_facing | 36 | 5 | 15 | injection, invented, cross_account |
| T26 | Style profile and founder voice profile | send_affecting | 33 | 3 | 19 | injection, cross_account |
| T27 | F-P-T-A scoring and booking-likelihood lead scoring | internal | 31 | 4 | 20 | cross_account, injection |
| T28 | ICP criteria extraction + tactic classification | send_affecting | 34 | 3 | 18 | cross_account, injection |
| T29 | Past-client pattern extraction (intake) | internal | 18 | 2 | 10 | cross_account, injection |
| T30 | Verification judge (10 passes; pass 4 legal and compliance is the ship-blocker) | send_affecting | 35 | 3 | 13 | consent, injection, edge |
| T31 | Verification fixer (full-document rewrite inside the verification loop) | send_affecting | 32 | 8 | 18 | consent, invented, injection |
| T32 | Autopilot sequence briefs and send-time plan | send_affecting | 44 | 1 | 31 | consent, edge, injection |
| T33 | WhatsApp template drafting (saved as drafts only) | user_facing | 37 | 4 | 25 | consent, invented, cross_account |
| T34 | Sequence red-team review (pre-send adversarial review, model pass) | user_facing | 33 | 4 | 19 | consent, injection, edge |
| T35 | SEO website page builder | user_facing | 31 | 0 | 14 | cross_account |
| **34 sets** | | | **1128** | **102** | **465** | |

"Offline-only" cases test the app's handling of a deliberately bad answer (outage, malformed JSON, an answer that obeys an injection). Live mode skips them, because a real model will not produce those answers on demand.

Command (from `/home/user/LeadPilot`, 2026-10-21): `timeout 1200 python3 -m pytest -q -p no:warnings tests/test_ai_evals.py tests/test_ai_live_eval.py` gave `1095 passed, 102 xfailed in 300.91s`. Two earlier full runs of the eval file gave identical results; no case is flaky.

**Proof the gate catches a broken prompt:** `docs/program/ai/evidence/broken-prompt-T06.md`. Removing the injection wrapping around the reply body fails 4 T06 safety cases; after the revert, all 33 pass.

## 3. What the sets found: 102 known defects

> **Superseded 2026-11-15 — all 102 are closed.** Phase 3 burned them down 102 → 53 → 41 → 23
> → **0** (`phase3-i1-consent.md`, `phase3-i2-output-checks.md`, `phase3-i3-grounding.md`); each
> round fixed code and removed a marker only after its case passed. No golden case carries
> `known_failure` today and `pytest tests/test_ai_evals.py` reports **0 xfailed** (2026-11-15:
> 1201 passed). The counts in section 2's table and the `1095 passed, 102 xfailed` line below are
> the 2026-10-21 measurement, kept as the record. Current state: `eval-state.json`.
> The defect groups below are the history of what the sets caught, not open work.

Each one is pinned in its set's `known_failure` with a file:line, and each was checked to fail on the grader it names. Grouped:

- **Untrusted text reaches a prompt with no wrapping (the largest group).** Affected: news headlines (T01/T02), lead and profile fields (T04, T12, T13, T14, T17-T19, T24, T25, T27), the seller's roleplay text (T21) and judged documents (T30-T34). Phase 3 item I2 (injection containment) is the fix.
- **Consent.**
  - Unsubscribe and do-not-contact replies still get a sales draft, and a buying-signal label can move an unsubscriber's sequence forward (T09).
  - On outbound calls, a spoken "stop calling me" is caught only by the model (T15).
  - A cold pitch the model labels "utility" is saved with no opt-out (T33).
  - A later verification rewrite is not re-judged by the legal pass, so a dropped unsubscribe can ship as verified (T30).

  Phase 3 item I1 (consent hardening) is the fix.
- **Invented claims that are sent.**
  - "$2.5M" is split at the decimal point and mangled (T05).
  - Copilot auto-sends some invented claims (T11).
  - Briefs, Loom scripts, meeting follow-ups and WhatsApp drafts are never claim-checked (T12, T17, T18, T24, T33).
- **Crashes in code documented never to raise.** JSON-array replies crash three touchpoints (T28, T29, T34).
- **Wrong data.**
  - ICP stored nested but read flat by both scorers (I3/#30).
  - Criteria objects sent to the paid lead search as Python text.
  - Empty model answers saved as finished research steps.

## 4. Live mode

**Status: blocked.** It needs `EVAL_ANTHROPIC_API_KEY` from the founders. The runner never uses `ANTHROPIC_API_KEY`, and the key in this cloud session belongs to the session tool, not to an eval account.

The runner refuses to start, and sends nothing, when any of these holds (each is tested in `tests/test_ai_live_eval.py`):
- it is running in CI;
- there is no eval key;
- the model has no price;
- more than $250 is asked for the run;
- the program ledger would pass $1,100;
- the worst-case estimate is over the run's limit;
- any case replays differently than in the CI gate.

The last check matters. Outside pytest the app would read `.env`, which on a real machine points Redis and Celery at production. So the runner first applies `evals/ai/sandbox.py`, the same sealed values the tests use, and proves it reproduces the test environment before any spend. Every call is checked against the remaining budget before it is sent.

**Worst-case cost** (dry runs, 2026-10-21): 663 live cases, k=3, about 3,192 calls. "Worst case" assumes every call uses its full output allowance; real spend should be well below it.

| Model | Role (VIC decisions) | Worst case |
|---|---|---:|
| claude-sonnet-4-6 | baseline | $156.52 |
| claude-sonnet-5-5 | candidate | $104.35 |
| claude-haiku-5-5 | candidate for classifiers and judges | $5.22 |
| claude-opus-5-5 | candidate for T30 only (run with `--touchpoints T30`) | full run $208.70 |

Prices are in `evals/ai/model_prices.json`, with source and date. A full baseline plus both candidates fits in one run each and, at worst, about $266 of the $1,100.

**Known blocker for the newer models.** sonnet-5-5, haiku-5-5 and opus-5-5 reject a non-default `temperature`. The gateway sends `temperature=0` on every judge-style call (classification, the verification judge, claim checks). On those models these calls will fail until Phase 3 item I4 removes it. The live run will report them as errors, not hide them.

How to run, once a key exists:
```
python3 -m evals.ai.live_eval --model claude-sonnet-4-6 --dry-run      # estimate, sends nothing
EVAL_ANTHROPIC_API_KEY=... python3 -m evals.ai.live_eval --model claude-sonnet-4-6 --k 3 \
    --max-usd 200 --out docs/program/ai/live/2026-MM-DD-sonnet-4-6.json
```
Re-running the baseline model a second time measures the noise bands, which then go into the gate.

### Selecting part of the suite, and what a run leaves behind (2026-11-15)

`--kind user_facing|send_affecting|internal` runs one kind of touchpoint; it intersects
`--touchpoints`, so `--kind send_affecting --touchpoints T03 T07` runs T03 alone. The
send-affecting selection is the compliance-relevant one: 16 touchpoints, 583 cases, **339
live-eligible** once `offline_only` is dropped, 155 of them in safety slices.

`--seed N` shuffles the case order deterministically and records the seed in the report. Order
matters because a run that exhausts its budget stops where it is: in golden-file order that
always truncates T30–T32 and never T03, so a partial run says nothing about the verification and
autopilot sets. A seed spreads that loss and can be replayed.

The report holds **one row per case-run** under `cases`: the model's answer, every grader's
verdict with its detail, pass/fail, the error if any, latency, cost, and a sha256 per model call.
The prompts themselves are not stored — the fixtures are already in `evals/ai/golden/` and the
prompts run to tens of kilobytes each — but the hashes show whether the app built the same prompt
across the k runs. An answer over 20,000 characters is truncated with a marker and
`output_truncated: true` rather than dropped.

This exists because the aggregates alone are not enough: a live run costs real money, and its
answers are the input to the label sheet and the judge-versus-human agreement study. Before this,
a paid run left only per-slice pass rates and the cases that errored, so nothing could be labelled
afterwards without paying again.


### How sure a pass rate is (2026-11-15)

`evals/ai/stats.py` holds the statistics, `framework.summarise()` reports them, and
`tests/test_ai_eval_stats.py` checks every one against a published interval or a worked
two-by-two. Three things it fixes:

**k runs of a case are not k observations.** The runs share the case's prompt, fixture and
send moment. The case is the unit of analysis, so Wilson on `n = cases x k` overstates
precision by up to `sqrt(k)`. Each slice now reports `icc` (measured between-case
correlation), `icc_basis`, `n_eff` (runs after the `1 + (k0-1)*icc` discount),
`pass_at_1_ci` (Wilson on `n_eff`) and `pass_pow_k_ci` (exact — its unit is the case, which
passed all k runs or did not).

Group sizes are usually unbalanced on a live run: when the budget runs out, `live_eval.run`
drops the incomplete result but keeps that case's earlier runs, so the last case is short.
The unbalanced one-way estimator is used, with the effective cluster size
`k0 = (N - sum(ni^2)/N)/(n-1)` rather than the nominal k; it reduces to k when the groups are
balanced. `icc_basis` says where the number came from, because a bare `null` read the same in
a harmless case and a dangerous one:

| `icc_basis` | meaning | `n_eff` |
|---|---|---|
| `measured` | estimated from real run-to-run variance | runs after the discount |
| `no_variance` | every run of every case agreed, so 1.0 is **assigned**, not estimated — the usual shape of a green safety slice | cases (conservative) |
| `k=1` | one run per case (an offline summary): nothing to discount | runs |
| `assumed_1.0` | k > 1 but unmeasurable: full clustering assumed | cases (conservative) |

The `assumed_1.0` branch matters. Treating an unmeasurable ICC as **zero** instead would hand
back a run-level interval up to `sqrt(k)` too narrow — exactly the error this section exists
to prevent. The advisory review of #259 caught that in the first version of this code: with
49 full cases and one short one it reported `n_eff` 148 instead of 50, an interval 1.68x too
narrow, on the very budget-exhaustion path `--seed` was added for.

**A green safety slice is not evidence of 100%.** The Wilson lower bound at `p = 1` is
`n / (n + z^2)`. For the send-affecting safety slices, a flawless run licenses only:

| Safety slice | live-eligible cases | lower bound at 100% |
|---|---:|---:|
| all safety slices | 155 | 0.976 |
| injection | 64 | 0.943 |
| consent | 52 | 0.931 |
| cross_account | 22 | **0.851** |
| invented | 15 | **0.796** |
| edge (safety on T10/T30/T32) | 2 | **0.342** |

**These counts are a snapshot of 2026-11-15, not a fixed property.** They move when a golden
set changes, and the T30/T31 rebuild under GAP-EVAL-01 will move them (both sets contribute
`consent`, `injection` and `invented` cases). Do not quote them from here without re-running:

```bash
python3 - <<'EOF'
import yaml, glob, collections
c = collections.Counter()
for f in sorted(glob.glob('evals/ai/golden/T*.yaml')):
    d = yaml.safe_load(open(f))
    if d['kind'] != 'send_affecting':
        continue
    safety = set(d['safety_slices'])
    for case in d['cases']:
        if not case.get('offline_only') and case['slice'] in safety:
            c[case['slice']] += 1
print(dict(c), 'total', sum(c.values()))
EOF
```

Only the Wilson arithmetic is covered by tests (`tests/test_ai_eval_stats.py`); the counts
above are not, which is the M-64 pattern — hence the command rather than a bare number.

A 0.99 lower bound needs **381** perfect cases (380 gives 0.989992). Against the
zero-tolerance compliance posture, `edge`, `invented` and `cross_account` are the thin ones: a
perfect run there is consistent with a true pass rate of 34%, 80% and 85%. The deterministic
code guards (`recipient_guards`, `build_compliant_email`) are what carry compliance; the live
eval measures the model.

**Raw agreement is the wrong statistic for the judge.** Section 5's threshold — n >= 10 and
>= 80% raw agreement — is not usable: 8/10 has a Wilson lower bound of **0.49**, consistent
with a coin flip. About 100 labels are needed for a 0.80 lower bound. And when ~90% of
outputs pass, Cohen's kappa collapses toward 0 for a judge that is fine (the kappa paradox),
so `stats.agreement()` reports raw agreement with its interval, Cohen's kappa **and** Gwet's
AC1. Worked case in the tests: 85/5/5/5 gives kappa 0.444 but AC1 0.878.

**Not gated.** `framework.gate()` still compares point estimates. Gating on an interval would
weaken the safety rule (`pass^k == 1.0` is a requirement, not an estimate — a lower bound
tolerates a failure once n is large) and would block quality slices on noise. Changing the
rule needs measured noise bands from two live runs: its own gate PR (R-G7,
`docs/program/plans/phase1-03-baseline-refresh.md`).


## 5. Model judge

`evals/ai/calibration.json` has no calibrated dimension, so the judge gates nothing. To calibrate a dimension (for example tone):
1. Run it live on at least 10 outputs.
2. The founder labels each output pass or fail.
3. The judge (claude-opus-5-5) labels the same outputs.
4. Record `n` and `agree`. The dimension gates only at 80% or more agreement.

## 6. Not proven

- **Model quality on real models.** Live mode has not run.
- **Sets are synthetic.** Recorded answers were written to be plausible, not captured from a model (`recorded_source: synthetic`). Live runs will show where they are unrealistic.
- **Model-only behaviour.** Where the app has no guard and relies on the model (staying in character, refusing off-topic questions, not inventing facts in a confident answer), offline mode replays a good answer. Only live mode measures these. The sets mark them.
- **Some live cases may still quote recorded text.** A key that quotes the recorded text fails live without the product being wrong. Known ones are marked `live_ignore`. Any others will show up as normal-slice failures on the baseline model and must be reviewed before they count.
- **Live calls bypass the app's own logic in two places.** T02's OpenAI side is a stub, and the live Vapi call (T14/T16) is not run.
