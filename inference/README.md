# FeltCraft H3 独立推理服务

当前为 CODE_READY_GPU_PENDING。训练侧已跑过 1024。HTTP 真实出图、LoRA 匹配和 2048 均需在 RTX 5090 验证。此目录与产品运行进程独立。

## 云端准备

在空闲的单卡 Linux 实例上操作。使用已有训练环境，避免与训练或其他服务争用显存。以下命令从独立检出目录运行。

```bash
cd /workspace/feltcraft
git clone --depth 1 --single-branch -b feature/image-generation/h3-feltcraft-lora https://github.com/Dr-Omega/felt-craft-lab.git m1-service
cd m1-service
export FELT_PYTHON=/workspace/feltcraft/ai-toolkit/.venv/bin/python
export FELT_CONFIG="$PWD/inference/config.example.yaml"
"$FELT_PYTHON" -V
git -C /workspace/feltcraft/ai-toolkit rev-parse HEAD
nvidia-smi
"$FELT_PYTHON" -c 'import torch,torchao,fastapi,pydantic,uvicorn,yaml,PIL; print(torch.__version__,torch.version.cuda,torch.cuda.get_device_name(),fastapi.__version__,pydantic.__version__); from inference.model_registry import read_config; read_config().check_files()'
"$FELT_PYTHON" -m pip check
"$FELT_PYTHON" -m pip install --dry-run -r inference/requirements.txt
```

若环境由 uv 管理且没有 pip，可用 `uv pip check --python "$FELT_PYTHON"` 及 `uv pip install --python "$FELT_PYTHON" --dry-run -r inference/requirements.txt`。已有依赖满足时跳过安装。若有缺失，先检查计划是否只新增缺失的 HTTP 依赖，确认兼容后仅增装缺项。保留 Python 3.12.11、PyTorch 2.13.0+cu132、CUDA 13.2 和原 torchao。启动脚本不执行安装。

配置覆盖可复制示例为 inference/config.yaml 并重新导出 FELT_CONFIG 为绝对路径。各根目录使用绝对路径，子文件使用根目录下相对路径。Toolkit HEAD 必须是 512459554fec9f66efc3cad148b54cdebd530e98。HF_HOME 来自 hf_home，离线读取 MiniMaxAI/MiniMax-H3 的 FL2VA/tokenizer、processor、text_encoder 配置，请确认缓存与训练时一致。缺失时检查云端缓存和 HF_HUB_CACHE 环境变量。服务不读取训练 YAML 或加载辅助 Adapter。

**核实最终权重**。示例将无步数后缀的最终文件映射为 feltcraft-smoke-step100。对照训练日志、/workspace/feltcraft/configs/h3_image_smoke_v1.yaml 和权重元数据确认实际完成步数。仅使用已完成且不再被写入的 checkpoint。以下命令仅查看元数据和摘要。

```bash
"$FELT_PYTHON" - <<'PY'
from inference.model_registry import read_config
from safetensors import safe_open
from hashlib import file_digest
for key, path in read_config().models.items():
    if path:
        with path.open("rb") as f, safe_open(str(path), framework="pt", device="cpu") as weights:
            meta = weights.metadata() or {}
            print(key, file_digest(f, "sha256").hexdigest(), {k:v for k,v in meta.items() if "step" in k or k == "training_info"})
PY
```

## GPU 验收

**在启动常驻服务前运行**。脚本只管理自己创建的子进程。单卡依次运行三段，不能与另一份常驻模型并行。

```bash
"$FELT_PYTHON" -m inference.smoke
```

1. 在回环随机端口启动临时 HTTP 服务，随机 Token，等待 Ready 最多 20 分钟。固定苹果提示词和种子 42，生成 Step 100、重复、Base、带相同触发词的 Base、Step 50、切回 Base、切回 Step 100、零强度。比较 RGB 哈希，避免只因触发词差异就判定 LoRA 生效。
2. 退出临时服务，单独用新进程调用同一适配器探测 Step 100 的 2048。超时 40 分钟，OOM 或异常时记录退出状态。此规格没有开放 HTTP。
3. 即使探测失败仍重新启动 1024 HTTP 实例复测。查看 inference/smoke-*/ 下的 PNG 和 metrics.jsonl。峰值为每次请求 CUDA 重置统计后 PyTorch 分配与保留的字节数，含常驻权重，不代表整卡其他进程。记录加载至就绪时间及生成耗时。进程被系统强杀时可能仅有退出码。哈希不一致时检查非确定性与状态污染，人工核验风格、图片质量和权重身份。脚本异常退出需查日志，2048 失败单列，禁止据此开启高分辨率。仅在真实 GPU 验收后由负责人标记 M1_INFERENCE_SERVICE_PASS。

## 启动与访问

```bash
read -rsp 'API token: ' FELT_API_TOKEN; echo
export FELT_API_TOKEN
export FELT_PORT=8765
./inference/start.sh
```

单进程、单 Worker，仅监听 127.0.0.1。设置非空 FELT_API_TOKEN 时全部接口都要求 Authorization Bearer 请求头，未设置时本机可直接访问。请使用随机 ASCII 密钥。不要将密钥写入仓库。Windows PowerShell 隧道模板如下。

```powershell
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8765:127.0.0.1:8765 -p <SSH端口> <用户名>@<云主机>
```

在云端或隧道本地使用相同的 Token。以下示例使用 Bash。

```bash
curl -fsS -H "Authorization: Bearer $FELT_API_TOKEN" http://127.0.0.1:8765/ready
curl -fsS -H "Authorization: Bearer $FELT_API_TOKEN" -H 'Content-Type: application/json' \
  -d '{"prompt":"a red apple with a green leaf, isolated on a solid white background","model_id":"feltcraft-smoke-step100","width":1024,"height":1024,"seed":42,"steps":6,"guidance_scale":1.0,"lora_scale":1.0}' \
  http://127.0.0.1:8765/generate
```

|接口|约定|
|---|---|
|GET /health|进程存活返回 ok=true|
|GET /ready|基础模型加载成功后 200，加载中或失败 503。LoRA 首次使用时才验证键映射|
|GET /models|result.modelIds 及 sizes，仅公开可信 ID 和 HTTP 尺寸|
|POST /generate|必填 prompt 1–2048 字符、model_id。其余默认值同上。seed 为无符号 32 位，steps 1–6，蒸馏模型 guidance_scale 固定 1，lora_scale 0–2，尺寸仅 1024×1024|

成功响应为 ok=true 和 result，包含 requestId、modelId、imageBase64（纯 PNG Base64）、mimeType、实际 width 和 height、seed、elapsedMs（含 LoRA 和 PNG 编码，不含排队）、peakAllocatedBytes、peakReservedBytes。Base 和零强度原样保留用户提示词，其他请求统一前置一次 feltcraft_style。额外字段禁止。

失败响应如 `{"ok":false,"error":{"code":"queue_full"}}`。401 unauthorized，404 unknown_model，422 invalid_request 或 unsupported_size，429 queue_full 或 queue_timeout，503 not_ready，500 generation_failed 带 requestId。默认 1 个执行、2 个等待，等待最多 120 秒。请求断开不会提前释放 GPU。推理异常可能中断设备恢复，服务转为未就绪，检查日志后重启。

## 源码对应与本地测试

相对于指定 AI Toolkit 提交，参考 extensions_built_in/inference_engine/engine.py 的 _build_holder、_apply_loras 和 _run。

- extensions_built_in/diffusion_models/minimax_h3/minimax_h3_image.py 的 MinimaxH3ImageModel.get_train_scheduler、_resolve_comfy_file、build_sample_sigmas 和 generate_single_image 使用原生 FlowMatch 与 PDD 网格。
- 同目录 minimax_h3.py 的 MinimaxH3Model.load_model、set_device_state_preset、_stage_for_sampling、_stage_for_decode 负责加载和设备切换。BF16、convrot8、nvfp4、low_vram 和两项 50% offload。
- toolkit/config_modules.py 的 ModelConfig、GenerateImageConfig 和 toolkit/models/base_model.py 的 BaseModel.generate_images 管理采样与保存。在配置初始化后赋值提示词，避免内嵌 CLI 参数覆盖。
- toolkit/inference_lora.py 的 LoRAStack.load/apply/remove 调用 InferenceLoRA.load/attach/detach。逐次从文件读取 LoRA，按文件内矩阵和 alpha 使用训练权重，任何未匹配或跳过的键均拒绝。基础模型常驻，不合并权重。

在独立 CPU 测试环境运行以下命令。Mock 只测试服务行为。

```bash
python -m pip install -r inference/requirements.txt pytest httpx
python -m pytest -q inference/tests
bash -n inference/start.sh
```

M2 可在 Gateway 的 Provider 层映射 canonical prompt 和服务器侧 ID，复用 result.imageBase64 及现有图片归一化流程。读取超时应覆盖排队及实际生成时间。区分 429、503 与已提交但响应超时的请求，避免重复生图。M1 不替换 Seedream。
