# My PiggyBank live acceptance testing

## Run inside the development Codespace

This suite uses Python's standard library. It does not import the chatbot's
actions or substitute an LLM. It sends real messages to the running Rasa
REST webhook and verifies the returned text and the sender's tracker state.
The Flask/browser layer, including the clear button, is outside this suite.

Use the same action server and Rasa model as the web chat. If they are
already running, do not start a second copy. If not, open separate terminals:

```bash
rasa run actions
```

```bash
rasa run --enable-api
```

The runner uses `http://127.0.0.1:5005` by default, the same REST endpoint
as the Flask backend. Keep the development API port private; tracker
endpoints contain conversation state. If your local Rasa server already
requires a token, set `RASA_TEST_TOKEN` in the test terminal rather than
placing it in a command or report. No Flask server or browser is needed
for these tests.

### Start small

In a third terminal, using the existing project virtual environment:

```bash
python scripts/piggybank_live_tests.py --self-test
python scripts/piggybank_live_tests.py --suite quick
```

`--self-test` tests only the runner (including synthetic HTTP fixtures).
It is not a pass for the chatbot. `quick` replays the reported failed
conversation through the actual Rasa server. It verifies third-party
insurance, saving, refusal of a pending transfer, acceptance, undo,
recalculation, not saving, typo handling, cancellation and restored income.

### Suites

| Suite | Coverage |
|---|---|
| quick | One transcript regression, 26 turns at most |
| smoke | Seven core scenarios, 115 turns at most |
| language | 38 scenarios: varied save/refusal/insurance language, priority conflicts and whole allocations |
| cancellation | 50 scenarios: ten explicitly whole-draft cancellation phrases at each of five states |
| full | All 95 scenarios, up to 1,094 turns per run |

The full suite is serial and will take substantially longer (and may consume
LLM API credits). Use --list to inspect it, and run independent groups when
time permits. Natural paraphrases that the current bot does not support are
intentionally present; failing them reveals gaps rather than a broken runner.

```bash
python scripts/piggybank_live_tests.py --suite smoke
python scripts/piggybank_live_tests.py --suite smoke --case whole-allocation
python scripts/piggybank_live_tests.py --suite cancellation --case saved_budget_edit
python scripts/piggybank_live_tests.py --suite cancellation --case expense_edit-01
python scripts/piggybank_live_tests.py --suite language --case affirmative
python scripts/piggybank_live_tests.py --suite full --list
python scripts/piggybank_live_tests.py --suite quick --repeat 3
```

`--case` filters names by substring. `--repeat` creates a fresh sender for
each repeat. Use a separate report filename for each run if you want to keep
them all (e.g. `--report quick-run-2.json`). Use `--stop-on-failure` to stop
after the first failed scenario, `--verbose` to print all bot messages, and
`--timeout 150` to change the per-request deadline. By default responses
taking at least 10 seconds are reported as slow, not failed. Set
`--slow-seconds 10 --fail-slow` if latency is an explicit release gate.

### Interpret results

The script stops a scenario at its first failing assertion (rather than
creating cascading failures), continues to other scenarios, and returns a
nonzero exit code if any fail. It writes and atomically updates
`piggybank-live-report.json` after every completed/interrupted scenario.
The report contains synthetic conversation messages, selected synthetic slots,
the exact first failure, and response timings. Do not commit generated reports
unless your team intentionally wants them in Git. Each test uses a new
synthetic sender ID; it does not read or reset real chat users' trackers.

A pass requires the expected visible response, correct financial fields,
correct pending permission state, and an unchanged saved snapshot until a
save is explicitly expected. Restoring a saved budget verifies all its
snapshot fields, not just income. The tests allow equivalent numeric
representations rather than requiring identical float/string types.
A turn taking longer than the current Flask 120-second proxy timeout is
highlighted, even though REST acceptance tests do not invoke the proxy.

If a response is worded differently but is genuinely correct, inspect the
failure, then update the response assertion to accept the equivalent
wording without relaxing the financial/interaction requirements. Do not
change expectations merely to make a failing behavior pass.

## Recommended merge gate

1. Existing unit tests: `python -m unittest discover -s regression_tests`.
2. Existing CALM validation and E2E tests against the newly trained model.
3. Run this runner's `quick`, then `smoke` suite against the running model.
4. Run cancellation and language cases selected for the changed functionality.
5. Repeat a targeted scenario to detect inconsistent interpretations.
6. Review any remaining failures and slow turns before merging.

The suite is an acceptance-test specification, not proof the bot is flawless
or a substitute for UI usability testing. If Python action tests pass but
these tests fail, inspect the request, reply, financial slots and current
review state in the report alongside the Rasa server's debug log.
