# NetSuite profile

Adapts the domain-neutral engine to **NetSuite Ask Oracle agent logs**. Every
NetSuite-specific rule from the original workbench lives here as data, unchanged:

| File | Contents |
| :--- | :--- |
| `profile.json` | Display name *NetSuite AI Log Analysis Benchmarking Workbench*; report title **Gemini Model Performance Analysis on NetSuite Scenarios**; strict `json_array` format with `answer` as the user-visible field; the bill-number ID alias rule for the CLI |
| `rubric.json` | Version `2026.11.0` (the original rubric version, so earlier verdicts stay traceable): the five `llm_judge_presets.json` criteria `answerRelevance`, `plannerPlanEffectiveness`, `plannerExecutionTrajectory`, `partialResultCommunication`, `notAvailableHandling` |
| `signatures.json` | Failure signatures, including the NetSuite router `IllegalStateException` pattern |
| `demo_scenario.json`, `demo_log.json` | The original synthetic demo (vendor-payment scenario with one router crash) |
| `mock_answers.json` | Ground-truth answers for the CLI's `--mock` mode |

Use it:

```bash
ANALYSIS_PROFILE=netsuite python -m backend.app
python -m backend.benchmark.cli --data-dir ./Oct1_data --profile netsuite
```

`tests/integration/test_app_stream.py::TestNetSuiteProfile` guards parity: this profile
must reproduce the original workbench's verdicts and its exact content-addressed span IDs.
The original NetSuite brief is preserved in
[`prompts/examples/netsuite_master_prompt.md`](../../../prompts/examples/netsuite_master_prompt.md).
