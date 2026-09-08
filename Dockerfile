# syntax=docker/dockerfile:1
FROM pytorch/pytorch:2.6.0-cuda12.4-cudnn9-runtime AS runtime

ENV DEBIAN_FRONTEND=noninteractive

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/work/.cache/huggingface \
    FIRETRACK_FFMPEG=/usr/bin/ffmpeg

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        ca-certificates \
        ffmpeg \
        git \
        libglib2.0-0 \
        libgl1 \
    && rm -rf /var/lib/apt/lists/*

# requirements.txt pins the classifier v0.1.0 release wheel and its SHA256.
# Install dependencies before copying app sources so source edits reuse this layer.
COPY requirements.txt ./
RUN python -m pip install --upgrade pip \
    && python -m pip install -r requirements.txt

COPY pyproject.toml README.md ./
COPY firetrack ./firetrack
COPY vendor ./vendor
COPY scripts ./scripts

# sam3==0.1.2 omits this vocabulary, and the repo ignores the local .gz copy.
# Fetch the official asset at a fixed commit before packaging vendor.sam3_assets.
ADD --checksum=sha256:924691ac288e54409236115652ad4aa250f48203de50a9e4722a6ecd48d6804a \
    https://raw.githubusercontent.com/facebookresearch/sam3/a13e358df479a80938c8bfed0e0754bea8fdb277/assets/bpe_simple_vocab_16e6.txt.gz \
    vendor/sam3_assets/bpe_simple_vocab_16e6.txt.gz

RUN python -m pip install --no-deps .

# The app packages the SAM3 BPE vocab under vendor/sam3_assets and passes it to
# SAM3 explicitly. Keep this compatibility copy too because sam3==0.1.2 also
# looks under <site-packages>/assets in some code paths.
RUN ASSETS_DIR="$(python -c 'import os,sam3; print(os.path.join(os.path.dirname(os.path.dirname(sam3.__file__)), "assets"))')" \
    && mkdir -p "$ASSETS_DIR" \
    && cp vendor/sam3_assets/bpe_simple_vocab_16e6.txt.gz "$ASSETS_DIR/" 

# SAM3 and classifier checkpoints use the same Hugging Face cache at runtime.
# The classifier's repo, commit and checksum are packaged in
# vendor/moonshot_classifier_assets/fire-moonshot-classifier-model.json.
# Prepare an external cache with `python scripts/prepare_models.py --sam3 --classifier`
# and the same mounted HF_HOME used at runtime. Pass an authorized token for gated models.
# The default image excludes weights; the optional offline target below includes them.
RUN mkdir -p /work
VOLUME ["/work"]
EXPOSE 8080

ENTRYPOINT ["firetrack"]
CMD ["webui"]

# Build with --target offline and --secret id=hf_token,env=HF_TOKEN.
# Keep bundled weights outside /work so mounting user inputs cannot hide them.
FROM runtime AS offline
ENV HF_HOME=/opt/firetrack/huggingface
RUN --mount=type=secret,id=hf_token,required=true \
    HF_TOKEN_PATH=/run/secrets/hf_token python scripts/prepare_models.py --sam3 --classifier

ENV HF_HUB_OFFLINE=1
# Check the completed cache with no token and no network before exporting the image.
RUN --network=none python scripts/prepare_models.py --sam3 --classifier --offline-available

# Keep plain `docker build .` compatible with the existing external-cache image.
FROM runtime AS online
