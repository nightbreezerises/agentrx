# AgentRx 核心链路复现说明

## 结论

本地仓库是 AgentRx 官方仓库，`origin=https://github.com/microsoft/AgentRx.git`。已新建可迁移 conda 环境：

```bash
conda activate agentrx
```

官方最小 IR 示例可跑通；官方 static/dynamic/judge 端到端依赖 Azure/TRAPI LLM 凭据，当前机器没有可用 Azure 登录，所以 static 阶段会在 `DefaultAzureCredential` 取 token 时失败。为跑通核心诊断链路，我没有改 `src/` 核心逻辑，而是用已有/自定义 python_check invariant 做离线 smoke：

```text
raw SkillsBench trajectory
-> AgentRx-loadable events JSON
-> trajectory IR
-> smoke invariants
-> checker validation log
-> offline judge report
-> typed edit proposal
```

## 实际运行记录

### 1. 官方 Tau IR smoke

命令：

```bash
env MPLCONFIGDIR=/tmp/mpl_agentrx AZURE_TOKEN_CREDENTIALS=dev AGENT_VERIFY_ENDPOINT=http://localhost \
  /home/hdl/miniconda3/envs/agentrx/bin/python run.py \
  trajectories/tau-retail/hallucination_doubt.json \
  --domain tau --stage ir --run-name official_tau_ir_smoke_conda
```

结果：成功。

输出：

```text
runs/official_tau_ir_smoke_conda/trajectory_ir.json
```

### 2. 官方 static 阶段

命令使用同一个 Tau 样例和 run dir，只跑 `--stage static`。结果：失败，原因是当前环境没有 Azure CLI / VSCode / azd 登录凭据，`DefaultAzureCredential` 无法取 token。这不是代码路径错误，而是官方 LLM 阶段的凭据前置条件未满足。

### 3. 官方 checker smoke

命令使用仓库自带的 `src/invariants/out/static_tau.json`：

```bash
env PYTHONPATH=/home/hdl/code/skill_bundle/AgentRx/src SKIP_NL=1 DEBUG=0 LOG_VERBOSE=0 \
  /home/hdl/miniconda3/envs/agentrx/bin/python -m invariants.checker \
  --domain tau \
  --input-path trajectories/tau-retail/hallucination_doubt.json \
  --static-invariants src/invariants/out/static_tau.json \
  --dynamic-invariants-dir runs/official_tau_ir_smoke_conda/no_dynamic_invariants \
  --policy-path data/policies/retail_policy.txt \
  --out-dir runs/official_tau_checker_smoke
```

结果：checker 成功执行，但 `violations_tau.json` 为空。主要原因是该预生成 invariant 文件里的 trigger 多为 `step_index: 1`，在这个样例上没有实际命中后续 assistant tool-call 步。

### 4. SkillsBench 失败轨迹转换与诊断 smoke

源轨迹：

```text
/home/hdl/code/skill_bundle/graph-of-skills/results/skillsbench/dialogue_parser_no_skill/local-qwen-dialogue-parser-no-skill/dialogue-parser__oLb9b79/agent/trajectory.json
```

源结果：reward=0，`AgentTimeoutError`，raw Qwen agent 反复使用 `nano` / 字面控制键，未生成 `/app/dialogue.json`。

新增桥接脚本：

```text
scripts/agentrx_skillsbench_bridge.py
```

生成文件：

```text
summary/skillsbench_dialogue_parser_agentrx_events.json
summary/skillsbench_dialogue_parser_invariants.json
summary/skillsbench_dialogue_parser_judge_report.json
summary/skillsbench_dialogue_parser_typed_edit_proposal.json
```

AgentRx IR 输出：

```text
runs/skillsbench_dialogue_parser_ir_smoke/trajectory_ir.json
```

Checker 输出：

```text
runs/skillsbench_dialogue_parser_checker_smoke/skillsbench-dialogue-parser__oLb9b79/violations_magentic.json
runs/skillsbench_dialogue_parser_checker_smoke/skillsbench-dialogue-parser__oLb9b79/telemetry_magentic.json
runs/skillsbench_dialogue_parser_checker_smoke/skillsbench-dialogue-parser__oLb9b79/debug_skips_magentic.json
```

结果：成功。产生 21 条 violation，最早 violation 是 checker 内部 step 1，对应 IR index 2：agent 在第一轮 action 中创建 placeholder `parse_script` stub 并立即执行，后续进入编辑器循环。

## 核心模块定位

| 功能 | 代码位置 | 说明 |
|---|---|---|
| Pipeline entry | `run.py` | `STAGES = ["ir", "static", "dynamic", "check", "judge", "report"]`，负责串联全流程 |
| trajectory normalization | `src/ir/trajectory_ir.py` | `load_trajectories` 读 raw，`tau_bench_ir` / `magentic_ir` / `flash_ir` / `markdown_ir` 转 IR，`validate_ir` 校验 |
| domain wiring | `src/invariants/domain_registry.py` | 注册 domain、tools、policy、IR converter |
| static constraints | `src/invariants/static_invariant_generator.py` | `StaticInvariantGenerator.run()` 调 LLM 生成静态 invariant |
| dynamic constraints | `src/invariants/dynamic_invariant_generator.py` | `DynamicInvariantGenerator.run_file()` / `run_from_ir_data()` 生成 step-level invariant |
| checker | `src/invariants/checker.py` | `AllVerifier.verify_trajectory()` 执行 `python_check` / `nl_check`，输出 violations / telemetry / debug skips |
| validation log | `checker_results/<task_id>/` | `violations_<domain>.json` 是 violation log；`telemetry_<domain>.json` 记录每条检查执行情况 |
| judge | `src/judge/judge.py` | `TAXONOMY_DATA`、`STEP_INDEX_PROMPT_TEMPLATE`、`run_single_iteration()` 做 root-cause step + failure taxonomy |
| report | `src/reports/analyze_failure_frequencies.py` | 从 judge 输出统计 failure frequency 并画图 |

## 输入格式

AgentRx raw loader 接受以下 wrapper key：

```text
traj / events / messages / trajectory / spans
```

最稳的自定义输入格式：

```json
{
  "trajectory_id": "my-trace",
  "instruction": "task text",
  "events": [
    {"role": "user", "content": "..."},
    {"role": "agent", "content": "..."},
    {"role": "tool", "content": "..."}
  ]
}
```

标准 IR：

```json
{
  "trajectory_id": "my-trace",
  "instruction": "task text",
  "steps": [
    {
      "index": 1,
      "substeps": [
        {"sub_index": 1, "role": "user", "content": "..."}
      ]
    }
  ]
}
```

Invariant 最小格式：

```json
{
  "invariants": [
    {
      "assertion_name": "name",
      "taxonomy_targets": ["InvalidInvocation"],
      "invariant_type": "SCHEMA",
      "event_trigger": {"step_index": "*", "role_name": "agent"},
      "check_type": "python_check",
      "python_check": {
        "function_name": "name",
        "args": ["trajectory", "current_step_index"],
        "code_lines": ["def name(trajectory, current_step_index):", "    return True"]
      },
      "nl_check": {}
    }
  ]
}
```

## 输出格式

Checker violation：

```json
{
  "task_id": "skillsbench-dialogue-parser__oLb9b79",
  "step_index": 1,
  "assertion_name": "no_placeholder_parse_script_stub",
  "invariant_type": "SCHEMA",
  "check_type": "python_check",
  "severity": "medium",
  "check_hint": "...",
  "evidence": {"matched_substeps": []},
  "taxonomy_targets": ["InvalidInvocation", "Instruction/PlanAdherenceFailure"]
}
```

Offline judge report：

```json
{
  "trajectory_id": "skillsbench-dialogue-parser__oLb9b79",
  "critical_failure_step": 1,
  "critical_failure_step_ir_index": 2,
  "failure_category": "Invalid Invocation",
  "validation_log_summary": {"n_violations": 21}
}
```

Typed edit proposal：

```json
{
  "edit_type": "replace",
  "target": {
    "skill_or_adapter": "SkillsBench dialogue-parser execution skill",
    "scope": "file creation and parser implementation commands"
  },
  "proposal": {
    "replace_behavior": "Use a non-interactive file-write recipe and implement parse_script before executing it."
  }
}
```

## 接我们方法的位置

最自然的接入点有三个：

1. Raw trajectory adapter：在 `load_trajectories` 之前或旁路生成 `{trajectory_id, instruction, events}`。GoS / SkillsBench / SkVM 的 rollout log 都可以先转成这个薄格式。
2. Constraint source：不要一开始依赖 AgentRx LLM generator；先把我们的 skill contract、retrieval contract、artifact contract 转成 `python_check` invariant，必要时再补 `nl_check`。
3. Judge replacement：保留 `checker` 的 validation log，把 `src/judge/judge.py` 的 taxonomy judge 换成我们的 counterfactual skill attribution judge，输出 typed edit proposal。

长期要做干净集成，可以在 `domain_registry.py` 注册 `gos` / `skillsbench` domain，并在 `trajectory_ir.py` 增加手写 converter；短期不需要改核心，直接生成 `events` wrapper 即可。

## Failure report -> typed edit proposal

转换规则：

```text
violation.assertion_name
+ violation.taxonomy_targets
+ evidence.matched_substeps
+ task reward / exception
-> root cause
-> affected skill / adapter / retrieval relation
-> edit_type
-> proposal payload
```

建议映射：

| Failure type | Typed edit |
|---|---|
| InvalidInvocation | replace / envelope-edit，修正命令模板、参数格式、artifact path |
| Instruction/PlanAdherenceFailure | reorder / envelope-edit，加入执行前后检查 |
| MisinterpretationOfToolOutput | add verifier skill / replace reasoning skill |
| InventionOfNewInformation | add provenance check / replace hallucination-prone skill |
| SystemFailure | skip / retry-policy edit，不应修改 skill 语义 |

本次 SkillsBench 示例的 proposal 是 `replace`：把 dialogue-parser 执行 skill 替换为非交互式文件写入与 artifact 校验流程，证据见：

```text
summary/skillsbench_dialogue_parser_typed_edit_proposal.json
```

