FROM pytorch/pytorch:2.3.1-cuda12.1-cudnn8-devel

RUN apt-get update && apt-get install -y --no-install-recommends \
    git apt-transport-https ca-certificates locales \
 && rm -rf /var/lib/apt/lists/*

# UTF-8 locale for safe logging
RUN locale-gen en_US.UTF-8 || true
ENV LANG=en_US.UTF-8
ENV LC_ALL=en_US.UTF-8

WORKDIR /workspace

ENV HF_HOME=/workspace/.cache/huggingface
ENV TRANSFORMERS_CACHE=/workspace/.cache/huggingface/transformers
ENV HF_HUB_ENABLE_HF_TRANSFER=1
# HF Token for accessing gated models - pass at runtime: docker run -e HF_TOKEN=hf_...
# ENV HF_TOKEN="your_token_here"  # Do not commit real tokens

COPY requirements.txt .
RUN pip install -r requirements.txt

ENV PYTHONHASHSEED=0
ENV OMP_NUM_THREADS=8
ENV MKL_NUM_THREADS=8

ENV PYTHONPATH=/workspace
ENV TOKENIZERS_PARALLELISM=false
ENV CUDA_VISIBLE_DEVICES=0
ENV TORCH_DISABLE_CUDA_FUSER=1        # improves determinism in some kernels
ENV CUBLAS_WORKSPACE_CONFIG=:16:8     # deterministic GEMMs

CMD ["python", "-m", "tools.stage_c.run_pipeline_c"]
