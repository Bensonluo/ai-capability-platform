#!/usr/bin/env python3
"""cap —— 原子能力接入 CLI(ARCHITECTURE §4 L3 平台原生/Golden Path 兑现)。

命令:
  init      <slug>   从工厂模板生成能力包骨架(契约 mock 开箱可测,复制粘贴位齐备)
  check     <slug>   跑包内测试(pytest)+ 同步工厂标准件 —— 三道门禁之 eval 冒烟
  gen-contract <slug> 从 schemas.py 生成 OpenAPI 契约 JSON(写入包内 contract.json)
  register  <slug>   注册进控制面(登录→能力→版本,契约+eval 基线随版本带上)

约定:stdlib-only;能力包 = 工厂模板的"填空"实例,升级走 make sync-factory。
用法示例:
  python tools/cap.py init asr-demo --display-name "语音转写(样例)" --category asr --owner platform-team
  python tools/cap.py check asr-demo
  python tools/cap.py register asr-demo --pricing token=0.001
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TEMPLATE = REPO / "template-poc-serving"
CAPABILITIES = REPO / "capabilities"

VALID_CATEGORIES = ["cv", "ocr", "asr", "llm", "rag", "data"]

# 工厂标准件:直接复制(升级经 make sync-factory);生成件:按 slug 渲染
COPY_FILES = [
    "schemas.py",
    "kernel/__init__.py",
    "kernel/base.py",
    "kernel/example_detector.py",
    "Dockerfile",
    "requirements.txt",
    "bentofile.yaml",
    "tools/loadtest.py",
    "tools/replay.py",
]
COPY_DIRS = ["framework", "tests", "evals"]

MAKEFILE_TEMPLATE = """TEMPLATE := ../../template-poc-serving
FACTORY := framework kernel/base.py kernel/preprocess.py kernel/ocr.py Dockerfile

.PHONY: sync-factory test serve image

# 工厂外壳与模板同源:构建前同步(模板升级 → 全部能力一次性吃到)
sync-factory:
\t@for f in $(FACTORY); do \\
\t\tcp -r $(TEMPLATE)/$$f ./$$(dirname $$f) 2>/dev/null || cp -r $(TEMPLATE)/$$f .; \\
\tdone
\t@echo "factory synced from template"

test: sync-factory
\t{pytest} test_kernel.py -q

serve: sync-factory
\tKERNEL=kernel.{module}:{cls} \\
\tCAP_REQUEST_MODEL=schemas:{req} \\
\tCAP_RESPONSE_MODEL=schemas:{resp} \\
\tCAP_NAME={slug} \\
\tbentoml serve service:CapabilityService --port 3000

image: sync-factory
\tdocker build -t cap/{slug}:0.1.0 .
"""

NEXT_STEPS = """
下一步(按 HANDOFF 移交规范填空):
  1. schemas.py                → 按业务契约改字段(这就是对外 API)
  2. kernel/{module}.py        → 算法内核:load/preprocess/_infer_raw/postprocess 五处粘贴位
                                 (mock 实现可直接跑通全流程,替换时删除 mock 保留形状)
  3. eval/ 放 golden 数据集     → 无基线无法验收"工程化后精度没掉"
  4. make -C capabilities/{slug} test        → 三道门禁之 eval 冒烟
  5. python tools/cap.py check {slug}
  6. python tools/cap.py gen-contract {slug}
  7. python tools/cap.py register {slug} --pricing 计量维度=单价
     (打印 capability_id/version_id → 回填 deploy 清单 → docker build → k3d import → rollout)
"""


def _camel(slug: str) -> str:
    return "".join(w.capitalize() for w in slug.split("-"))


def _render_capability_yaml(slug: str, display: str, category: str, owner: str, module: str, cls: str,
                            interaction: str = "sync", metering_dim: str = "image_count",
                            metering_unit: str = "张", extra_note: str = "") -> str:
    return f"""# {slug} 能力契约 —— 平台按此文件纳管(注册中心数据源)。
# 由 tools/cap.py init 生成;五个区块(契约/计量/SLA/运行时/可观测)按 HANDOFF 如实填写。
apiVersion: capability.factory/v1
kind: AtomicCapability
metadata:
  id: {slug}
  displayName: {display}
  version: 0.1.0
  owner: {owner}
  description: >
    (TODO:一句话业务描述 —— 目录页直接展示,能力市场口碑机制的入口)
spec:
  category: {category}
  interaction: {interaction}
  contract:
    openapi: auto-generated
    entrypoint: service:CapabilityService
    requestModel: schemas:{cls}Request
    responseModel: schemas:{cls}Response
  kernel:
    entrypoint: kernel.{module}:{cls}
  # material_types: []   # §13 检查点引擎预留:按材料类型选能力(文档类能力填写)
  metering:
    dimensions:
      - name: {metering_dim}   # TODO:换成业务计量维度(按张/页/音频秒/token…)
        unit: {metering_unit}
        extractor: {metering_dim}
  sla:
    tier: standard
    p99_ms: 800
    availability: 0.99
  runtime:
    workers: 2
    maxConcurrency: 8
    trafficConcurrency: 64
    timeoutSeconds: 15
    batching:
      enabled: false
      maxBatch: 16
      maxDelayMs: 50
      maxQueue: 256
    observability:
      recordSampleRate: 0.1
      logLevel: INFO
"""


def cmd_init(args: argparse.Namespace) -> int:
    slug = args.slug
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug):
        print(f"✗ slug 必须是 DNS-1123 小写格式: {slug}")
        return 2
    if slug not in VALID_CATEGORIES and args.category not in VALID_CATEGORIES:
        print(f"✗ category 必须是: {', '.join(VALID_CATEGORIES)}")
        return 2
    target = CAPABILITIES / slug
    if target.exists():
        print(f"✗ {target} 已存在(能力包不覆盖)")
        return 2

    module = slug.replace("-", "_")
    cls = _camel(slug)
    # 工厂示例内核的类名/契约是 DetectRequest/Response —— 模板骨架沿用其形状,
    # 算法工程师替换 schemas.py + kernel 实现时再改名(外壳经 env 自动适配,零改码)
    cls = "Detect"

    if args.mode in ("stream", "async-job"):
        return _init_by_mode(args, slug, target, module, cls)

    target.mkdir(parents=True)
    # 1) 工厂标准件复制
    for f in COPY_FILES:
        src = TEMPLATE / f
        dst = target / f
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, dst)
    for d in COPY_DIRS:
        shutil.copytree(TEMPLATE / d, target / d, dirs_exist_ok=True)
    (target / "kernel" / "preprocess.py").write_text(
        (TEMPLATE / "kernel" / "preprocess.py").read_text()
    )
    (target / "kernel" / "ocr.py").write_text((TEMPLATE / "kernel" / "ocr.py").read_text())

    # 2) 生成件
    (target / "capability.yaml").write_text(
        _render_capability_yaml(slug, args.display_name, args.category, args.owner, module, cls)
    )
    req_model, resp_model = f"{cls}Request", f"{cls}Response"
    (target / "Makefile").write_text(
        MAKEFILE_TEMPLATE.format(
            pytest="../.venv/bin/python -m pytest", module=module, cls=cls, slug=slug,
            req=req_model, resp=resp_model,
        )
    )
    (target / "eval" / "README.md").parent.mkdir(parents=True, exist_ok=True)
    (target / "eval" / "README.md").write_text(
        "# golden 数据集放这里:样例图 + labels.json(字段真值)\n"
        "# 口径:字段级准确率(与 control-plane eval runner 一致);无基线无法验收。\n"
    )
    (target / ".gitignore").write_text("__pycache__/\n*.pyc\n.venv/\nrecordings/\n")

    print(f"✓ 能力包已生成: {target}")
    print(f"✓ 骨架 = 工厂 mock 内核(开箱可测)+ 全部标准件;算法工程师按 NEXT STEPS 填空")
    print(NEXT_STEPS.format(slug=slug, module=module))
    return 0


def _init_by_mode(args, slug: str, target: Path, module: str, cls: str) -> int:
    """stream/async-job 模式骨架(参照 llm-demo 实证实现;工厂标准件同 sync)。"""
    cls = "Detect"  # 沿用工厂 mock 契约形状(替换时改名)
    display = args.display_name
    category = args.category
    owner = args.owner

    target.mkdir(parents=True)
    for f in COPY_FILES:
        src = TEMPLATE / f
        dst = target / f
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, dst)
    for d in COPY_DIRS:
        shutil.copytree(TEMPLATE / d, target / d, dirs_exist_ok=True)
    shutil.copy(TEMPLATE / "kernel" / "preprocess.py", target / "kernel" / "preprocess.py")
    shutil.copy(TEMPLATE / "kernel" / "ocr.py", target / "kernel" / "ocr.py")

    if args.mode == "stream":
        (target / "capability.yaml").write_text(
            _render_capability_yaml(slug, display, category, owner, module, cls,
                                    interaction="stream",
                                    metering_dim="token_count", metering_unit="帧",
                                    extra_note="交互模式 = stream(SSE/NDJSON 逐帧)。")
        )
        (target / "Makefile").write_text(
            MAKEFILE_TEMPLATE.format(
                pytest="../.venv/bin/python -m pytest", module=module, cls=cls, slug=slug,
                req=f"{cls}Request", resp=f"{cls}Response",
            ).replace(
                "\tbentoml serve service:CapabilityService --port 3000",
                "\tCAP_STREAM_REQUEST_MODEL=schemas:%sRequest \\\n\tCAP_STREAM_METERING_DIM=token_count \\\n\tbentoml serve service:CapabilityService --port 3000" % cls,
            )
        )
        # 流式 mock 内核 + 契约(开箱可测:确定性切帧)
        (target / "kernel" / f"{module}.py").write_text(
            _STREAM_KERNEL_TPL.format(module=module, cls=cls, slug=slug)
        )
        (target / "schemas.py").write_text(_STREAM_SCHEMAS_TPL.format(cls=cls, slug=slug))
        (target / "test_kernel.py").write_text(_STREAM_TEST_TPL.format(cls=cls, module=module, slug=slug))
    else:  # async-job
        (target / "capability.yaml").write_text(
            _render_capability_yaml(slug, display, category, owner, module, cls,
                                    interaction="async-job",
                                    metering_dim="task_count", metering_unit="任务",
                                    extra_note="交互模式 = async-job(慢任务走 control-plane /jobs 通道,长超时)。")
        )
        (target / "Makefile").write_text(
            MAKEFILE_TEMPLATE.format(
                pytest="../.venv/bin/python -m pytest", module=module, cls=cls, slug=slug,
                req=f"{cls}JobRequest", resp=f"{cls}JobResult",
            )
        )
        (target / "kernel" / f"{module}.py").write_text(
            _ASYNC_KERNEL_TPL.format(module=module, cls=cls, slug=slug)
        )
        (target / "schemas.py").write_text(_ASYNC_SCHEMAS_TPL.format(cls=cls, slug=slug))
        (target / "test_kernel.py").write_text(_ASYNC_TEST_TPL.format(cls=cls, module=module, slug=slug))

    print(f"✓ {args.mode} 能力包已生成: {target}")
    print(NEXT_STEPS.format(slug=slug, module=module))
    return 0


# ---- stream/async-job 模式骨架模板(参照 llm-demo 实证实现) ------------------

_STREAM_KERNEL_TPL = '''"""{cls} 流式内核 —— 确定性 mock(替换点:接真实 LLM/ASR 流式推理)。

流式协议:stream_predict(req) 异步生成器,逐帧 yield 增量文本;
外壳 /stream_predict 端点包装为 NDJSON 流,流末按帧数计量(token_count)。
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Any

from kernel.base import BaseKernel
from schemas import {cls}Request

ANSWER = "根据平台知识库，针对「{{prompt}}」的解答：本能力通过统一网关对外提供流式服务（鉴权/限流/计量）。"


class {cls}(BaseKernel[{cls}Request, None]):
    name = "{slug}"
    version = "0.1.0"
    RequestModel = {cls}Request

    def load(self) -> None:
        pass  # mock:无权重

    def warmup(self, n: int = 1) -> None:
        """流式内核覆写:mock 无权重,不需要预热(BentoML 启动在事件循环内)。"""
        pass

    def sample_input(self) -> dict[str, Any]:
        return {{"prompt": "平台是什么"}}

    async def stream_predict(self, req: {cls}Request) -> AsyncGenerator[str]:
        answer = ANSWER.format(prompt=req.prompt)
        for ch in answer[: req.max_tokens * 2]:
            yield ch
            await asyncio.sleep(0.02)

    def predict(self, req: {cls}Request):
        raise NotImplementedError("流式能力请走 /stream_predict 端点")
'''

_STREAM_SCHEMAS_TPL = '''"""{slug} 契约 —— 流式文本生成(交互模式 stream,SSE/NDJSON 逐帧)。"""
from __future__ import annotations

from pydantic import BaseModel, Field


class {cls}Request(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000, description="用户提问")
    max_tokens: int = Field(default=64, ge=1, le=256, description="最大生成帧数")


class {cls}StreamFrame(BaseModel):
    delta: str
    index: int
'''

_STREAM_TEST_TPL = '''"""{slug} 流式内核单测:逐帧产出/确定性/上限。"""
from __future__ import annotations

import asyncio

import pytest

from kernel.{module} import {cls}
from schemas import {cls}Request


@pytest.fixture
def kernel():
    k = {cls}()
    k.load()
    return k


def _frames(kernel, prompt: str, max_tokens: int = 64) -> list[str]:
    async def run():
        return [f async for f in kernel.stream_predict({cls}Request(prompt=prompt, max_tokens=max_tokens))]
    return asyncio.run(run())


def test_stream_yields_frames(kernel):
    frames = _frames(kernel, "平台是什么")
    assert len(frames) > 10


def test_stream_deterministic(kernel):
    a = "".join(_frames(kernel, "退货政策"))
    b = "".join(_frames(kernel, "退货政策"))
    assert a == b


def test_max_tokens_cap(kernel):
    frames = _frames(kernel, "平台是什么", max_tokens=4)
    assert len("".join(frames)) <= 8
'''

_ASYNC_KERNEL_TPL = '''"""{cls} 异步任务内核 —— 确定性 mock(慢任务示例;真实内核替换 predict)。"""
from __future__ import annotations

import time
from typing import Any

from kernel.base import BaseKernel
from schemas import {cls}JobRequest, {cls}JobResult


class {cls}(BaseKernel[{cls}JobRequest, {cls}JobResult]):
    name = "{slug}"
    version = "0.1.0"
    RequestModel = {cls}JobRequest

    def load(self) -> None:
        pass

    def sample_input(self) -> dict[str, Any]:
        return {{"rows": [{{"id": 1, "name": "示例"}}]}}

    def predict(self, req: {cls}JobRequest) -> {cls}JobResult:
        """慢任务:真实实现可为分钟级(平台 jobs 通道长超时 120s/条)。"""
        time.sleep(0.5)  # mock 处理耗时
        cleaned = [r for r in (req.rows or []) if r.get("name")]
        return {cls}JobResult(cleaned_rows=cleaned, processed=len(req.rows or 0))
'''

_ASYNC_SCHEMAS_TPL = '''"""{slug} 契约 —— 异步批任务(交互模式 async-job,经 control-plane /jobs 通道)。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class {cls}JobRequest(BaseModel):
    rows: list[dict[str, Any]] = Field(default_factory=list, description="待处理数据行")


class {cls}JobResult(BaseModel):
    cleaned_rows: list[dict[str, Any]] = Field(default_factory=list)
    processed: int = 0
'''

_ASYNC_TEST_TPL = '''"""{slug} 异步内核单测:mock 处理/确定性。"""
from __future__ import annotations

import pytest

from kernel.{module} import {cls}
from schemas import {cls}JobRequest


@pytest.fixture
def kernel():
    k = {cls}()
    k.load()
    return k


def test_process_rows(kernel):
    resp = kernel.predict({cls}JobRequest(rows=[{{"id": 1, "name": "a"}}, {{"id": 2, "name": ""}}]))
    assert resp.processed == 2
    assert len(resp.cleaned_rows) == 1
'''


# ---- HANDOFF 五物评分卡(HANDOFF.md 移交标准的可执行版) ----------------------

def _check_five_items(pkg: Path, slug: str) -> tuple[int, list[str]]:
    """返回 (得分数, 每项结论行)。五物缺一是移交被退回的依据,不是流程刁难。"""
    lines: list[str] = []
    score = 0

    def ok(item: str, note: str) -> None:
        nonlocal score
        score += 1
        lines.append(f"  ✓ {item} —— {note}")

    def miss(item: str, note: str) -> None:
        lines.append(f"  ✗ {item} —— {note}")

    # ① 权重 + 推理代码(kernel 入口可导入)
    kernel_dir = pkg / "kernel"
    has_kernel = kernel_dir.exists() and any(
        f.suffix == ".py" and f.name not in ("__init__.py", "base.py", "example_detector.py", "ocr.py", "preprocess.py")
        for f in kernel_dir.glob("*.py")
    )
    if has_kernel:
        ok("① 权重+推理代码", f"kernel/ 有业务内核(load/predict 填空完成)")
    else:
        miss("① 权重+推理代码", "kernel/ 只有工厂标准件,业务内核未填(POC 粘贴处还空着)")

    # ② 输入/输出契约(schemas.py 有 Request + Response/StreamFrame/JobResult)
    contract_ok = False
    schemas_f = pkg / "schemas.py"
    if schemas_f.exists():
        stext = schemas_f.read_text()
        has_req = "Request" in stext or "JobRequest" in stext
        has_resp = any(k in stext for k in ("Response", "StreamFrame", "JobResult"))
        contract_ok = has_req and has_resp
    if contract_ok:
        ok("② 输入输出契约", "schemas.py 定义了请求/响应模型(对外 API 即此)")
    else:
        miss("② 输入输出契约", "schemas.py 缺 Request/Response(或 StreamFrame/JobResult)模型")

    # ③ Eval 数据集 + POC 基线
    has_baseline = False
    for eval_dir in (pkg / "eval", pkg / "evals"):
        if (eval_dir / "baseline.json").exists():
            has_baseline = True
            break
    has_samples = any(
        d.exists() and any(d.glob("labels*.json")) for d in (pkg / "eval" / "samples", pkg / "evals")
    )
    if has_baseline and has_samples:
        ok("③ Eval 数据集+基线", "baseline.json + 样例标注齐(没基线就无法验收'工程化后精度没掉')")
    elif has_baseline:
        miss("③ Eval 数据集+基线", "有 baseline.json 但缺样例标注(labels*.json)——基线要可复现")
    else:
        miss("③ Eval 数据集+基线", "无 baseline.json(POC 基线:至少典型输入+边界+已知坏例)")

    # ④ 资源画像(capability.yaml spec.runtime 完整)
    cap_yaml = pkg / "capability.yaml"
    runtime_ok = False
    if cap_yaml.exists():
        ytext = cap_yaml.read_text()
        runtime_ok = all(k in ytext for k in ("maxConcurrency", "timeoutSeconds", "workers"))
    if runtime_ok:
        ok("④ 资源画像", "capability.yaml runtime 完整(并发/超时/worker)")
    else:
        miss("④ 资源画像", "capability.yaml 缺 runtime 字段(maxConcurrency/timeoutSeconds/workers)")

    # ⑤ 已知坏例(eval 样例里有低质/失败标注 —— 防回归资产)
    has_bad = False
    for labels in list((pkg / "eval" / "samples").glob("labels*.json")) + list((pkg / "evals").glob("*.jsonl")):
        try:
            content = labels.read_text()
        except OSError:
            continue
        if "low" in content or "failure" in content or "bad" in content:
            has_bad = True
            break
    if has_bad:
        ok("⑤ 已知坏例", "eval 集含低质/失败样例(工程化重点测试用例,防回归)")
    else:
        miss("⑤ 已知坏例", "eval 集无坏例标注(低质图/边界输入/失败 case——没有它,门禁拦不住回归)")

    return score, lines


def cmd_check(args: argparse.Namespace) -> int:
    pkg = CAPABILITIES / args.slug
    if not pkg.exists():
        print(f"✗ {pkg} 不存在(先 init)")
        return 2
    # 工厂同步(标准件升级→能力吃)
    subprocess.run(["make", "-C", str(pkg), "sync-factory"], check=False)

    # ---- HANDOFF 五物评分卡(移交自检:算法团队对着这张卡补齐,免往返) ----
    score, lines = _check_five_items(pkg, args.slug)
    print(f"\n━━ HANDOFF 移交评分卡:{args.slug} ━━")
    print("\n".join(lines))
    print(f"  移交完整度:{score}/5" + ("  ✅ 可移交" if score == 5 else "  ⚠ 缺项补齐后再移交(HANDOFF 标准)"))
    print()

    # ---- pytest(eval 冒烟) ----
    # 注意:直接调 pytest 二进制时 `-m pytest` 会被解析成 marker 过滤(17 全 deselect 实测),
    # 必须走 `python -m pytest` 模块调用
    venv_python = CAPABILITIES / ".venv" / "bin" / "python"
    pytest_cmd = [str(venv_python) if venv_python.exists() else "python3", "-m", "pytest", "-q"]
    r = subprocess.run(pytest_cmd, cwd=pkg, check=False)  # 全包收集(工厂 tests/ 或根级 test_*)
    if r.returncode == 0:
        print(f"✓ eval 冒烟通过(pytest;压测/回放见 tools/)")
    else:
        print(f"✗ 测试未通过(exit {r.returncode})")
        return r.returncode
    # 评分不足 5 不算失败(自检工具),但退出码带信息:10+score 便于 CI 区分
    return 0 if score == 5 else 10 + (5 - score)


def _gen_contract_dict(slug: str) -> dict:
    """从包内 schemas.py 生成 OpenAPI 3.1 契约(pydantic → JSON Schema)。"""
    pkg = CAPABILITIES / slug
    sys.path.insert(0, str(pkg))
    try:
        import schemas  # noqa: PLC0415 —— 动态加载目标包
    finally:
        sys.path.pop(0)
    req = next(getattr(schemas, n) for n in dir(schemas) if n.endswith("Request"))
    # 流式契约的出参可能是 *StreamFrame(无 *Response)—— 优先 Response,回退 Frame
    names = [n for n in dir(schemas) if n.endswith(("Response", "StreamFrame"))]
    resp = next(getattr(schemas, n) for n in names)
    return {
        "openapi": "3.1.0",
        "info": {"title": slug, "version": "0.1.0"},
        "paths": {
            "/predict": {
                "post": {
                    "summary": (getattr(schemas, "__doc__") or slug).strip().splitlines()[0][:60],
                    "requestBody": {"content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{req.__name__}"}}}},
                    "responses": {"200": {"description": "结果", "content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{resp.__name__}"}}}}},
                }
            }
        },
        "components": {"schemas": {req.__name__: req.model_json_schema(), resp.__name__: resp.model_json_schema()}},
    }


def cmd_gen_contract(args: argparse.Namespace) -> int:
    contract = _gen_contract_dict(args.slug)
    out = CAPABILITIES / args.slug / "contract.json"
    out.write_text(json.dumps(contract, ensure_ascii=False, indent=2))
    print(f"✓ 契约已生成: {out}")
    return 0


def _login(base: str, password: str) -> str:
    req = urllib.request.Request(
        f"{base}/api/v1/auth/login",
        data=json.dumps({"password": password}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)["token"]


def _api(base: str, token: str, method: str, path: str, body: dict | None = None) -> tuple[int, dict | str]:
    req = urllib.request.Request(
        f"{base}{path}",
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            payload = r.read()
            return r.status, (json.loads(payload) if payload else "")
    except urllib.error.HTTPError as e:
        payload = e.read()
        try:
            return e.code, json.loads(payload)
        except (ValueError, UnicodeDecodeError):
            return e.code, payload.decode(errors="replace")


def cmd_register(args: argparse.Namespace) -> int:
    base = args.control_plane
    password = args.admin_password or os.environ.get("CAP_ADMIN_PASSWORD", "")
    if not password:
        print("✗ 管理员密码:--admin-password 或 CAP_ADMIN_PASSWORD")
        return 2
    token = _login(base, password)

    # 契约 + 基线
    contract = _gen_contract_dict(args.slug)
    baseline_path = CAPABILITIES / args.slug / "eval" / "baseline.json"
    baseline = json.loads(baseline_path.read_text()) if baseline_path.exists() else None

    # 能力注册(已存在则复用)
    pricing = None
    if args.pricing:
        dim, _, price = args.pricing.partition("=")
        pricing = {dim: float(price)}
    code, resp = _api(
        base, token, "POST", "/api/v1/capabilities",
        {"slug": args.slug, "display_name": args.display_name, "category": args.category,
         "owner_team": args.owner, "pricing": pricing, "interaction": args.interaction, "implementation": args.implementation},
    )
    if code == 201:
        print(f"✓ 能力已注册: id={resp['id']} slug={resp['slug']}")
    elif code == 409:
        print(f"• 能力已存在,复用: {args.slug}")
    else:
        print(f"✗ 注册失败 {code}: {resp}")
        return 1

    # 版本注册(契约+eval 基线随版本带上 —— 版本流门禁的证据)
    code, ver = _api(
        base, token, "POST", f"/api/v1/capabilities/{args.slug}/versions",
        {"version": args.version, "image": f"cap/{args.slug}:{args.version}",
         "contract": contract, "eval_baseline": baseline},
    )
    if code == 201:
        print(f"✓ 版本已注册: id={ver['id']} v{ver['version']} (eval_baseline={'有' if ver['has_eval_baseline'] else '无'})")
    elif code == 409:
        print(f"• 版本 {args.version} 已存在(重复注册幂等)")
    else:
        print(f"✗ 版本注册失败 {code}: {ver}")
        return 1

    print(f"""
回填提示:
  deploy/ 下该能力的 Deployment env: CAP_CAPABILITY_ID={{见 catalog API}}
  然后镜像构建/导入/滚动(docker build → k3d import → kubectl set image)""")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="cap", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="从工厂模板生成能力包骨架")
    p_init.add_argument("slug")
    p_init.add_argument("--display-name", required=True)
    p_init.add_argument("--category", default="cv", choices=VALID_CATEGORIES)
    p_init.add_argument("--owner", default="platform-team")
    p_init.add_argument("--mode", default="sync", choices=["sync", "stream", "async-job"],
                        help="交互模式:sync(同步)/stream(SSE 流式)/async-job(异步任务)")
    p_init.set_defaults(fn=cmd_init)

    p_check = sub.add_parser("check", help="包内测试 + 工厂同步(eval 门禁冒烟)")
    p_check.add_argument("slug")
    p_check.set_defaults(fn=cmd_check)

    p_gc = sub.add_parser("gen-contract", help="schemas.py → OpenAPI 契约 JSON")
    p_gc.add_argument("slug")
    p_gc.set_defaults(fn=cmd_gen_contract)

    p_reg = sub.add_parser("register", help="注册能力+版本进控制面")
    p_reg.add_argument("slug")
    p_reg.add_argument("--display-name", required=True)
    p_reg.add_argument("--category", default="cv", choices=VALID_CATEGORIES)
    p_reg.add_argument("--owner", default="platform-team")
    p_reg.add_argument("--version", default="0.1.0")
    p_reg.add_argument("--interaction", default="sync", choices=["sync", "stream", "async-job"])
    p_reg.add_argument("--implementation", default="mock", choices=["real", "mock"])
    p_reg.add_argument("--pricing", help="计量维度=单价,如 token=0.001")
    p_reg.add_argument("--control-plane", default="http://localhost:8100")
    p_reg.add_argument("--admin-password", default="")
    p_reg.set_defaults(fn=cmd_register)

    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
