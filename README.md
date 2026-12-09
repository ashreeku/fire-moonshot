# FireTrack

FireTrack estimates drone trajectories from two or more static camera videos.
It uses SAM3 to track the drone in each video, then triangulates a 3D trajectory
when camera calibration is available.

## Docker

Pull the image:

```bash
docker pull ashreeku/firetrack:latest
```

Run the dashboard:

```bash
mkdir -p firetrack-work

docker run --rm -it --gpus all \
  -p 127.0.0.1:8080:8080 \
  -e HF_HOME=/hf \
  -v ~/.cache/huggingface:/hf \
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
- **No-mocap mode:** upload synchronized calibration clips with camera intrinsics,
  metadata, and one preprocessed `flight_reference.csv`; detect the drone and
  calibrate the cameras. Upload tracking runs separately to detect, triangulate,
  and classify trajectories using the saved camera calibration.

The flight CSV is prepared outside the app from ArduPilot or PX4 logs. Put it at
the top level of the calibration ZIP as `flight_reference.csv`. It may cover
multiple flights and must contain these columns (UTC and boot times are in
microseconds; altitude is meters AMSL):

```text
utc_time_us,boot_time_us,lat_deg,lon_deg,alt_amsl_m,source_log,clock_spread_us
```

`clock_spread_us` may be blank when the source log has only one GPS time fix.
The app selects one continuous flight by camera timestamps and rejects ambiguous
overlaps; tracking does not require a flight CSV for reconstruction.

At minimum, 2D detection requires videos and click annotations. 3D
triangulation requires at least two calibrated static cameras.

## CLI

The container exposes the `firetrack` command:

```bash
docker run --rm --gpus all ashreeku/firetrack:latest --help
```

Main commands:

```text
firetrack webui
firetrack format
firetrack clicks serve
firetrack detect
firetrack triangulate
firetrack run-all
```

Typical staged CLI flow:

```bash
docker run --rm --gpus all \
  -v /path/to/data:/data/raw:ro \
  -v /path/to/firetrack-work:/work \
  ashreeku/firetrack:latest format \
    --data-root /data/raw \
    --out-root /work/formatted

docker run --rm -it --gpus all \
  -p 127.0.0.1:8080:8080 \
  -v /path/to/firetrack-work:/work \
  ashreeku/firetrack:latest clicks serve \
    --data-root /work/formatted \
    --clicks-json /work/clicks.json \
    --host 0.0.0.0 \
    --port 8080

docker run --rm --gpus all \
  -e HF_HOME=/hf \
  -v ~/.cache/huggingface:/hf \
  -v /path/to/firetrack-work:/work \
  ashreeku/firetrack:latest detect \
    --data-root /work/formatted \
    --out-root /work/detections \
    --clicks-json /work/clicks.json

docker run --rm --gpus all \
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
token. Model weights are not included in the public repository.

## Local Development

Install locally from this directory:

```bash
python -m pip install -e .
python -m firetrack --help
```
