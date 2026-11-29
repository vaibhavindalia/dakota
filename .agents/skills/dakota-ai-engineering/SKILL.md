---
name: dakota-ai-engineering
description: Develops Dakota AI Copilot, Qwen integration, RAG, model serving, streaming, inference orchestration and GPU resource management.
---

# dakota-ai-engineering

## Engineering rules
- Preserve the existing local model architecture.
- Support the RTX 4060 MSI as the heavy inference machine.
- Do not load large models on the 16 GB HP development machine.
- Avoid duplicate model processes.
- Implement streaming, timeouts and cancellation correctly.
- Never return fabricated AI answers when inference fails.
- Keep retrieval sources and citations traceable.
- Separate verified facts from model-generated interpretations.
- Monitor VRAM, RAM and inference latency.
