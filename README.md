# FireTrack

FireTrack estimates drone trajectories from two or more static camera videos.
It uses SAM3 to track the drone in each video, then triangulates a 3D trajectory
when camera calibration is available.

## Docker

Pull the image:

```bash
docker pull ashreeku/firetrack:latest
```

On Linux, including EC2, pass `--user "$(id -u):$(id -g)"` to run containers
with the host user's numeric UID and GID. This keeps downloaded models and output
files owned by that user. The container does not need an account with the same
username. Create bind-mounted directories on the host first and ensure that the
user can write to them.

If earlier root containers created files in your personal Hugging Face cache,
stop any active downloads and repair ownership once on the host:

```bash
sudo chown -R "$(id -u):$(id -g)" "$HOME/.cache/huggingface"
```

Run the dashboard. Before the first detection, prepare SAM3 using
[Model Cache Preparation](#model-cache-preparation), or export an authorized
`HF_TOKEN` for runtime downloads:

```bash
mkdir -p "$HOME/.cache/huggingface" firetrack-work

docker run --rm -it --gpus all \
  --user "$(id -u):$(id -g)" \
  -p 127.0.0.1:8080:8080 \
  -e HF_TOKEN \
  -e HF_HOME=/hf \
  -v "$HOME/.cache/huggingface:/hf" \
  -v "$PWD/firetrack-work:/work" \
  ashreeku/firetrack:latest webui \
    --work-root /work \
    --host 0.0.0.0 \
    --port 8080
```

Open:

```text
http://127.0.0.1:8080
```

## Workflows

FireTrack supports two main workflows:

- **Dataset mode:** upload a structured multi-camera run with mocap files for
  calibration-backed 3D output and validation.
- **Upload videos mode:** upload arbitrary camera clips and provide camera
  intrinsics/extrinsics manually for mocap-free 3D triangulation.

At minimum, 2D detection requires videos and click annotations. 3D
triangulation requires at least two calibrated static cameras.

## CLI

The container exposes the `firetrack` command:

```bash
docker run --rm --gpus all --user "$(id -u):$(id -g)" ashreeku/firetrack:latest --help
```

Main commands:

```text
firetrack webui
firetrack format
firetrack clicks serve
firetrack detect
firetrack triangulate
firetrack classify
firetrack run-all
```

Typical staged CLI flow:

```bash
docker run --rm --gpus all \
  --user "$(id -u):$(id -g)" \
  -v /path/to/data:/data/raw:ro \
  -v /path/to/firetrack-work:/work \
  ashreeku/firetrack:latest format \
    --data-root /data/raw \
    --out-root /work/formatted

docker run --rm -it --gpus all \
  --user "$(id -u):$(id -g)" \
  -p 127.0.0.1:8080:8080 \
  -v /path/to/firetrack-work:/work \
  ashreeku/firetrack:latest clicks serve \
    --data-root /work/formatted \
    --clicks-json /work/clicks.json \
    --host 0.0.0.0 \
    --port 8080

docker run --rm --gpus all \
  --user "$(id -u):$(id -g)" \
  -e HF_TOKEN \
  -e HF_HOME=/hf \
  -v "$HOME/.cache/huggingface:/hf" \
  -v /path/to/firetrack-work:/work \
  ashreeku/firetrack:latest detect \
    --data-root /work/formatted \
    --out-root /work/detections \
    --clicks-json /work/clicks.json

docker run --rm --gpus all \
  --user "$(id -u):$(id -g)" \
  -v /path/to/data:/data/raw:ro \
  -v /path/to/firetrack-work:/work \
  ashreeku/firetrack:latest triangulate \
    --raw-root /data/raw \
    --formatted-root /work/formatted \
    --detections-root /work/detections \
    --out-root /work/triangulation
```

## Outputs

Common outputs are written under the mounted work directory:

```text
formatted/manifest.json
clicks.json
detections/<run>/<camera>/centroids.npz
detections/<run>/<camera>/summary.json
triangulation/<run>/trajectory.csv
triangulation/<run>/trajectory.npz
triangulation/<run>/summary.json
```

## SAM3 Weights

The detection stage uses the gated Hugging Face model `facebook/sam3`. Provide
access through an existing Hugging Face cache or an authorized Hugging Face
token. Model weights are not included in the public repository. The default
Docker image uses an external cache; the optional `offline` build target
bundles both SAM3 and classifier weights (see Offline Deployment below).

## Trajectory Classifier

The Docker build installs `fire-moonshot-classifier` version `0.1.0` from its
GitHub Release wheel. Both `requirements.txt` and `pyproject.toml` pin the release
URL and wheel SHA256. No classifier wheel needs to be committed to this repo.
The build also fetches the missing SAM3 BPE vocabulary from a fixed upstream
commit and verifies its checksum before packaging the asset.

Classifier model metadata is packaged at
`vendor/moonshot_classifier_assets/fire-moonshot-classifier-model.json`.
It records the Hugging Face `repo_id`, `filename`, full `revision` commit, and
model `sha256`. `firetrack.classify` reads it through `importlib.resources`, so
the same code works from the source tree and an installed package.

Build the image on a machine with internet access:

```bash
docker build -t firetrack:classifier-0.1.0 .
```

Download and verify the classifier weights before going offline:

```bash
mkdir -p "$HOME/.cache/huggingface"
docker run --rm --entrypoint python \
  --user "$(id -u):$(id -g)" \
  -e HF_HOME=/hf \
  -v "$HOME/.cache/huggingface:/hf" \
  firetrack:classifier-0.1.0 /app/scripts/prepare_models.py --classifier
```

The downloader uses `hf_hub_download` with the manifest's fixed commit and
checks the model's SHA256 before loading. Like SAM3, it uses the shared Hugging
Face cache, honoring `HF_HOME` (and `HF_HUB_CACHE` if set). On the host, the default
is `~/.cache/huggingface`. The standard image default is `/work/.cache/huggingface`;
the examples mount the host cache at `/hf`, matching the existing SAM3 setup.
The weights are not written into `vendor/` or bundled
into the default Docker image. Private models can use an authorized `HF_TOKEN` at
runtime, just like SAM3.

Classify a full tracking output without labels, SITL logs, or segmentation caches:

```bash
docker run --rm \
  --user "$(id -u):$(id -g)" \
  -e HF_HOME=/hf \
  -e HF_HUB_OFFLINE=1 \
  -v "$HOME/.cache/huggingface:/hf" \
  -v "$PWD/firetrack-work:/work" \
  firetrack:classifier-0.1.0 classify \
    --trajectory /work/triangulation/run_001/trajectory.csv \
    --output /work/classification/run_001/prediction.json \
    --offline
```

CSV and NPZ files are supported. Default `vision` mode reads reconstructed
positions; `--measurement-type mocap` selects ground-truth position columns for
explicit comparisons. Inputs use seconds and meters. Classification defaults
to CPU; use `--device cuda` with Docker GPU access if desired. Results are
printed as JSON and optionally saved to `--output`. The adapter passes the full
trajectory to the classifier without the dashboard's downsampling.

The Control page also has a **Classification** button immediately after
**Triangulate**, in both input modes. It becomes available when no job is running,
the pinned classifier model is cached, and at least one completed trajectory in
the selected mode has 10 finite position/time samples with distinct timestamps.
The server checks these conditions again when the button is pressed. Missing
requirements are shown below the buttons. The cache check does not download or
load a neural network; the worker verifies the model checksum before loading it.

Classification processes all eligible trajectories in the current mode, using the
full `trajectory.npz` (`times_s`, `trajectory_smooth`) in `vision` mode on CPU.
Camera checkboxes only select detection inputs. Coordinates must use meters and
vertical Z, with time in seconds. The worker reuses the loaded classifier and
writes `classification/<run>/prediction.json` (or
`classification/uploads/prediction.json`). The Control page displays results and
offers JSON downloads; the Results page shows the prediction beside the selected
3D trajectory. Changed trajectory contents invalidate the displayed prediction.
`Unknown` is a completed result with a reason, including missing turn segments or
insufficient accepted windows. Vote share is not a calibrated class probability.
**Run all** still runs formatting, detection, and triangulation; press
**Classification** afterward.

Existing triangulation conditions are unchanged: in Upload clips, the button
requires an idle worker, a valid calibration document, and at least two clips with
detection summaries. At execution, at least two calibration `video` names must
match saved centroid tracks; frame reconstruction also needs overlapping valid
observations and acceptable geometry/reprojection error. The 5-27 dataset button
only checks whether a job is running; its worker requires the formatted camera
data, detection tracks, and mocap/calibration inputs. Thus an enabled Triangulate
button alone does not guarantee a usable trajectory.

After editing dashboard sources, rebuild `firetrack:classifier-0.1.0` and restart
the webui container to use the updated page; the Docker command above only mounts
the cache and work outputs, not the application sources.

For Python callers:

```python
from firetrack.classify import build_classifier_predictor, classify_trajectory

result = classify_trajectory("trajectory.csv", local_files_only=True)

# Reuse one loaded network per worker when processing several trajectories.
predictor = build_classifier_predictor(local_files_only=True)
result = predictor.predict_trajectory("trajectory.npz")
```

With the default image, transfer it to the offline machine with `docker save` / `docker
load` and copy the populated Hugging Face cache directory separately, preserving its
files and symlinks. Mount that cache at the same configured `HF_HOME`. SAM3's
cache must also be populated while online if tracking is needed; the
`scripts/prepare_models.py --classifier` option only prepares the classifier. `--offline` forbids
classifier downloads; `HF_HUB_OFFLINE=1` also disables Hub requests for SAM3.
Missing cached classifier weights produce a prefetch instruction.

To update the package, change the release URL and wheel checksum in both
dependency files. To update weights, change the packaged model manifest's
commit and checksum. These are separate version pins.

## Model Cache Preparation

Model preparation is a deployment script, separate from the `firetrack` CLI.
Run it from a checkout with the project's Python dependencies installed:

```bash
# Choose either model, or both. With no model flag, the script prints a usage error.
python scripts/prepare_models.py --sam3
python scripts/prepare_models.py --classifier
python scripts/prepare_models.py --sam3 --classifier

# Verify the selected caches without downloading anything.
python scripts/prepare_models.py --sam3 --classifier --offline-available
```

The script defaults to the Hugging Face cache at `~/.cache/huggingface`; existing
`HF_HOME`, `HF_HUB_CACHE`, and `XDG_CACHE_HOME` settings are honored. Use the same
cache configuration for preparation and inference. Authentication uses an existing
Hugging Face login or `HF_TOKEN`. SAM3 requires approved access to `facebook/sam3`.
The script downloads SAM3's `config.json` and `sam3.pt`, or the classifier bundle
described by its packaged model manifest, and prints the selected checkpoint paths
as JSON. It does not load inference models or require a GPU. Selecting only the
classifier does not access SAM3 or require a SAM3 token.

To prepare models with Docker, first obtain access at
[facebook/sam3](https://huggingface.co/facebook/sam3) and create a
[read token](https://huggingface.co/settings/tokens) for that approved account.
Run the following in Bash. `read -rsp` prompts for the token without displaying
it or including its value in the command history; `export` makes it available
to Docker, and `-e HF_TOKEN` explicitly passes it into the container.

```bash
read -rsp "Hugging Face token: " HF_TOKEN
printf '\n'
export HF_TOKEN

mkdir -p "$HOME/.cache/huggingface"
docker run --rm --entrypoint python \
  --user "$(id -u):$(id -g)" \
  -e HF_TOKEN \
  -e HF_HOME=/hf \
  -v "$HOME/.cache/huggingface:/hf" \
  firetrack:classifier-0.1.0 /app/scripts/prepare_models.py --sam3 --classifier

unset HF_TOKEN
```

Use `--sam3` or `--classifier` alone to prepare only that model. `unset HF_TOKEN`
removes the token from the current shell after the command; enter and export it
again if a later command needs authentication. Downloaded files remain in the
host cache and are owned by the host UID/GID passed with `--user`.

On an online EC2 host, run this script during deployment before starting FireTrack,
then mount `~/.cache/huggingface` at `/hf` with `HF_HOME=/hf` as in the Docker examples.
For an offline host, populate the cache on an online machine and transfer it first,
or use the image containing both models below.

## Offline Deployment

For distribution to machines without internet, build the `offline` target so
the cache travels inside the image. SAM3 requires an account with access to
`facebook/sam3` and a Hugging Face token that can read it. Enter the token in
your local shell, then pass it as a BuildKit secret:

```bash
read -rsp "Hugging Face token: " HF_TOKEN
printf '\n'
export HF_TOKEN
docker build --target offline \
  --secret id=hf_token,env=HF_TOKEN \
  -t firetrack:offline-0.1.0 .
unset HF_TOKEN
```

If the download returns 403 / "not in the authorized list", request access at
<https://huggingface.co/facebook/sam3> and use a token from that approved account.

The secret is mounted only during the download step; no login command writes
it to the image. The offline target sets `HF_HOME=/opt/firetrack/huggingface`
and runs `python scripts/prepare_models.py --sam3 --classifier` to store both
caches in a normal image layer. It then sets
`HF_HUB_OFFLINE=1` and runs the cache check again with build networking disabled.
The standard `docker build .` continues to produce an image without weights.

The offline image includes:

```text
/opt/firetrack/huggingface/hub/
├── models--facebook--sam3/
│   ├── blobs/
│   ├── refs/main
│   └── snapshots/<commit>/
│       ├── config.json
│       └── sam3.pt
└── models--mhcho1994--fire-moonshot-classifier/
    ├── blobs/
    └── snapshots/<manifest-commit>/
        └── cnn_diversify_20260831_1429.inference.pt
```

SAM3 uses its upstream loader's default `main` revision; its `refs/main` file
must travel with the snapshots and blobs. The classifier uses the full commit
and SHA256 recorded in its model JSON. Runtime uses the revisions already
cached in that image.

Save the prepared image, transfer the tar file, and load it on the offline PC:

```bash
# Online build machine
docker save -o firetrack-offline-0.1.0.tar firetrack:offline-0.1.0

# Offline machine, after copying the tar file
docker load -i firetrack-offline-0.1.0.tar
docker run --rm --network=none --entrypoint python \
  --user "$(id -u):$(id -g)" \
  firetrack:offline-0.1.0 /app/scripts/prepare_models.py --sam3 --classifier --offline-available
```

Run the dashboard using the bundled cache:

```bash
mkdir -p firetrack-work
docker run --rm --gpus all \
  --user "$(id -u):$(id -g)" \
  -p 127.0.0.1:8080:8080 \
  -v "$PWD/firetrack-work:/work" \
  firetrack:offline-0.1.0 webui \
    --work-root /work --host 0.0.0.0 --port 8080
```

Keep the offline image's default `HF_HOME`: do not add the online examples'
`-e HF_HOME=/hf` or a cache mount over `/opt/firetrack/huggingface`. The `/work`
mount is for user data and does not hide the bundled cache.

Alternatively, prepare a separate cache using the standard image and the
Docker command in [Model Cache Preparation](#model-cache-preparation). That
example passes an approved account's token and the host UID/GID.

Transfer that image and the complete Hugging Face model cache directory, preserving
symlinks. Run with `-e HF_HOME=/hf -e HF_HUB_OFFLINE=1` and mount the transferred
cache at `/hf`, as in the classifier examples above.

## Local Development

Install locally from this directory using Python 3.10-3.12:

```bash
python -m pip install -e .
python -m firetrack --help
```
