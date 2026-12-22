# AV1 video

Status: implemented and tested without the RTX 5050 (AV1 on the CPU);
the steps that need the card are left.

## Why

The two RTX 3060s are leaving this host, and an RTX 5050 replaces them.
The 3060's NVENC (7th generation) encodes only H.264 and HEVC. The 5050's
(9th generation, Blackwell) also encodes AV1, which gives the same picture
at roughly 30 to 40% less bitrate. That matters most on Wi-Fi and phones,
and for 1080p60 (8 Mbit/s in H.264).

Browsers can't all decode AV1 in WebRTC, so H.264 stays as the fallback.
Viewers whose browser can decode AV1 get it automatically.

While at it, the configuration becomes easier for new users: with an
empty `[transcode]`, Sintonía starts on any machine, with or without a
GPU.

## How the codec is chosen

"Let WebRTC negotiate the codec" doesn't work directly here. MediaMTX
forwards what ffmpeg publishes and doesn't transcode, so a path carries
one codec. A WHEP offer that lists only AV1, for an H.264 path, fails.
So negotiation means the browser chooses which stream to read:

1. The server lists the codecs it offers, best first (AV1, then H.264),
   with each codec's `decode` policy, in `/api/config`.
2. For each codec, the browser checks what it can decode:
   - `RTCRtpReceiver.getCapabilities('video')` lists it (`video/AV1`);
   - for `decode = 'hardware'`,
     `navigator.mediaCapabilities.decodingInfo({type: 'webrtc', ...})`
     must also say decoding is `powerEfficient`, which means in hardware.
     A phone decoding 1080p60 AV1 in software drains the battery and
     drops frames.
3. It asks for the first codec that passes. `/api/watch` takes `codec`
   alongside `channel` and `profile`. The server starts, or reuses, the
   stream for that channel, profile and codec.
4. If a codec fails to start or play, the page tries the next one, and
   remembers that for the session.
5. If no offered codec passes (only possible when H.264 has
   `decode = 'hardware'`, or is off), the page says this browser can't
   play the stream.

## Configuration

```toml
[transcode]
# The GPU API, for decoding, deinterlacing, scaling and hardware
# encoders: 'auto', 'nvidia', 'vaapi', 'qsv' or 'none' (CPU only).
hwaccel = 'auto'
gpu = 0
audio_normalize = true
profiles = ['480p30', '720p30', '1080p30', '1080p60']
# Transcodes running at once, pre-warmed ones included.
max_streams = 12

[transcode.defaults]
desktop = '1080p60'
phone = '720p30'

# Tried in this order: AV1, then H.264, the fallback.
[transcode.codecs.av1]
encode = 'auto'
decode = 'hardware'

[transcode.codecs.av1.bitrates]
480p30 = '1M'
720p30 = '2M'
1080p30 = '3.5M'
1080p60 = '5.5M'

[transcode.codecs.h264]
encode = 'auto'
decode = 'any'

[transcode.codecs.h264.bitrates]
480p30 = '1.5M'
720p30 = '3M'
1080p30 = '5M'
1080p60 = '8M'
```

Everything above is the default. The config is not stable yet, so
`[transcode.bitrates]` goes away, with no compatibility shims.

### `hwaccel`

- `auto` (new default): tries NVIDIA, then VAAPI and QSV, then the CPU.
  The first that passes a test decode and encode wins. Without a usable
  GPU, Sintonía starts on the CPU and logs a warning that names what is
  missing, e.g. "no usable GPU (NVIDIA: no device), transcoding on the
  CPU".
- `nvidia`, `vaapi`, `qsv`: that GPU, or startup fails, as today.
- `none`: the CPU only. `encode = 'hardware'` is then a config error.

### `encode`, per codec

- `hardware`: on the GPU, or startup fails with a clear message.
- `software`: on the CPU (`libx264`, `libsvtav1`). The GPU, if there is
  one, still decodes, deinterlaces and scales; the frames are then
  downloaded for the CPU encoder.
- `off`: the codec is not offered.
- `auto` (default for every codec): on the GPU when a test encode at
  startup works. Otherwise:
  - H.264, the fallback, runs on the CPU, so there is always a codec
    every browser can play;
  - any other codec is off. It never runs on the CPU unless set to
    `software`.

  This difference comes from H.264's role as the fallback, not from
  rules per codec. What `auto` gives, with HEVC as a possible third codec:

  | Machine | AV1 | HEVC | H.264 |
  |---|---|---|---|
  | RTX 5050 | GPU | GPU | GPU |
  | RTX 3060 | off | GPU | GPU |
  | Older GPU, H.264 encoder only | off | off | GPU |
  | CPU only | off | off | CPU |

### `decode`, per codec

- `any`: every browser that can decode the codec gets it.
- `hardware`: only browsers that decode it in hardware get it.
- Defaults follow the same rule as `encode`: H.264, the fallback, gets
  `any`; every other codec gets `hardware`.
- H.264 with `decode = 'hardware'` is allowed, for deployments that want
  only clients decoding in hardware, but logs a warning: browsers that
  pass no codec can't play at all.

### `max_streams`

At the GeForce limit (12 NVENC sessions since driver 591.44, 8 before),
NVENC refuses to open another encoder and that ffmpeg exits at start. The
viewer gets a cryptic failure, and pre-warmed streams fail and retry.
With a cap, the server decides instead:

- pre-warming stops at the cap;
- a viewer takes precedence over pre-warming: at the cap, a pre-warmed
  stream stops to make room;
- past that, the viewer gets a clear "too many streams" error.

The cap counts every transcode, CPU ones included, since those need a
limit too. The default is 12. The driver doesn't report its limit: NVML
gives the sessions open now (`nvmlDeviceGetEncoderSessions`), not the
maximum, so there is no `auto`. That live count still goes in
`sintonia check`, to show other programs using NVENC on the host. I
believe the GeForce limit counts across the whole system, not per card;
to verify on the 5050.

How fast it adds up: streams are channel × profile × codec. A viewer
costs at most 3: the channel and two pre-warmed neighbours. Neighbours
are shared by viewers at the same profile and codec. So 4 viewers on
different channels, profiles or codecs reach 12. With the cap, up to 12
different streams can be watched, and pre-warming shrinks to make room.

### Validation

- `encode = 'hardware'` with `hwaccel = 'none'`: error.
- No codec left after `encode` and detection: error. Only possible with
  H.264 set to `off` and no other codec available.
- H.264 with `decode = 'hardware'`, or `off`: warning.

## Server

- **Streams are keyed by `(channel, profile, codec)`**, and paths always
  name the codec: `ch-6-1-1080p60-av1` and `ch-6-1-1080p60-h264`. Paths
  are internal (the page asks `/api/watch` for one), so renaming them
  breaks nothing.
- **Encoders** by `hwaccel`:
  - AV1: `av1_nvenc`, `av1_vaapi`, `av1_qsv`, or `libsvtav1` on the CPU;
  - H.264: as today, `libx264` on the CPU.

  The options are the low-latency equivalents of today's: no B-frames,
  the same GOP, and CBR with a `maxrate`.
- **RTP packetizing of AV1 is experimental in ffmpeg 8.1:** it needs
  `-strict experimental`, which I checked with jellyfin-ffmpeg 8.1.3-2,
  the latest release (2026-11-03). The image installs it unpinned from
  Jellyfin's apt repository, so each build gets the newest. MediaMTX
  v1.21.3 accepts AV1 over RTSP and sends it over WebRTC; this still
  needs checking end to end.
- **Startup** resolves `hwaccel` and each codec's `encode` with test
  encodes, and logs the result. `sintonia check` shows the encoder of each
  codec, and the NVENC sessions open on the host.
- **Pre-warming** warms neighbours at the viewer's profile and codec,
  within `max_streams`.

## UI

- No new control: the codec is automatic. No codec override in the gear
  menu, at least for now: the codec stays transparent to viewers.
- The signal details show the codec of the current stream, and whether
  it is encoded on the CPU.
- A message when the browser can't decode any offered codec.

## Our deployment

- No HEVC: clients are Linux, Windows and Android.
- **Until the card is installed**, production tests AV1 on the CPU:

  ```toml
  [transcode]
  hwaccel = 'nvidia'
  gpu = 1

  [transcode.codecs.av1]
  encode = 'software'
  decode = 'any'
  ```

  With `decode = 'any'`, desktops without AV1 hardware decoding get it
  too. SVT-AV1 at 1080p60 costs real CPU for each stream, pre-warmed ones
  included, so watch the load and keep the test to a few viewers. CPU
  streams use no NVENC sessions, but count toward `max_streams`.
- **With the card:**
  - the AV1 overrides go away (back to `auto`), and `decode` is set as
    preferred;
  - `gpu = 1` becomes `gpu = 0`, or both lines go and `hwaccel = 'auto'`
    finds it. The "NVENC fails on a single GPU other than 0" note in the
    README no longer applies on this host, but stays true in general;
  - the NVIDIA driver must support Blackwell (570 or later), and so must
    the container toolkit;
  - jellyfin-ffmpeg's NVENC must open AV1 sessions on the card;
  - the 5050 has one NVENC engine, as each 3060 had, and today only GPU 1
    encodes, so the capacity should be about the same. To measure.

## Steps

1. **Now, without the card:** check the whole path with `libsvtav1`:
   ffmpeg → RTSP → MediaMTX → WebRTC. Record which browsers report AV1,
   and whether decoding is power-efficient: desktop Chrome on Linux and
   Windows, Firefox, Android Chrome.
2. Configuration: `hwaccel = 'auto'`, `[transcode.codecs.*]`,
   `max_streams`, the validation; tests.
3. `transcode.py`: encoders per codec, `hwaccel` and `encode`, including
   GPU decoding with CPU encoding; tests.
4. Server: detection at startup, the codec in `/api/watch`, stream keys,
   paths, pre-warming, `max_streams` with viewers first, `sintonia check`;
   tests.
5. UI: choosing the codec, falling back, the codec in the signal details,
   the "can't play" message.
6. Deploy with AV1 on the CPU and test in production.
7. **With the card:**
   - the driver and container;
   - each profile in AV1 on several channels;
   - an AV1 viewer and an H.264 viewer at once;
   - NVENC session counts, whether the limit is per system, GPU load;
   - `max_streams`: fill it, and check that viewers take precedence;
   - tuning the AV1 bitrates by eye;
   - screenshots.
8. Docs: README (configuration, hardware notes), `docs/plan.md`.

## Decisions

- Paths always name the codec.
- No codec control for viewers: the codec is automatic.
- No codec list or priority in the configuration: AV1 first, H.264 as the
  fallback, in a fixed order.
- One table per codec, with the same controls: `encode`, `decode` and
  `bitrates`.
- `auto` is the default `encode` for every codec. Only H.264, as the
  fallback, falls back to the CPU.
- `decode` defaults the same way: `any` for H.264, `hardware` for the
  others. H.264 with `hardware` is allowed, with a warning.
- `hwaccel = 'auto'` becomes the default, so a first run works on any
  machine. It warns, instead of failing, when there is no usable GPU.
- `max_streams = 12` caps all transcodes, and viewers take precedence
  over pre-warming. There is no `auto`: the driver doesn't report its
  limit.
- HEVC is a possible follow-up, not part of this work. It would fit as a
  third table, with `decode = 'hardware'` by default.

## Implementation notes

Everything that doesn't need the card is done (steps 1 to 6, and 8).

- **Step 1, on this host:** jellyfin-ffmpeg 8.1.3-2 (SVT-AV1, with
  `-strict experimental` for RTP) → RTSP → MediaMTX v1.21.3 ("2 tracks
  (AV1, Opus)") → WebRTC → headless Chromium 160, which plays it.
  Headless Chromium lists AV1 in its WebRTC capabilities, and reports
  `powerEfficient: false` for every codec, H.264 included (no GPU).
  Firefox and real devices are still to check, in step 7.
- **CPU AV1:** `libsvtav1 -preset 10 -svtav1-params pred-struct=1:rc=2`
  (low delay, constant bitrate). With decoding and deinterlacing on the
  GPU and `hwdownload,format=nv12`, a 1080p60 stream encodes at 1.7× real
  time on this host's 12 cores and uses about 2.7 cores; the bitrates
  land on target (5.59 Mbit/s for 5.5M). In production it keeps real time
  (15.0 s of video in 15.0 s, 55.5 fps measured in a headless browser,
  which drops about as many frames with H.264).
- **Startup resolution** (`checks.resolve`) rewrites `hwaccel` and each
  `encode` in the configuration: after it, there is no `auto`, and
  command building stays a pure function. A GPU API passes when it opens
  the device and moves NV12 frames to it and back; an encoder passes when
  it encodes two test frames. On this host's 3060s: `nvidia`, AV1 off
  ("Provided device doesn't support required NVENC features"), H.264 on
  NVENC. Without a GPU: the CPU, with a warning naming why each API
  failed ("Cannot load libcuda.so.1", "No VA display found...").
- **`max_streams`:** a viewer at the limit stops the pre-warmed stream
  started longest ago; pre-warming plans only within the limit; past it,
  a 503 "Too many streams: 3 are running, the most allowed
  (transcode.max_streams)." Checked live with `max_streams = 3`.
- **Paths** are `ch-<number>-<profile>-<codec>`. Streams report `codec`
  and `cpu`; the signal details show e.g. "AV1 · Full HD 60 · CPU".
- **Choosing the codec** in the page: `RTCRtpReceiver.getCapabilities`,
  and `mediaCapabilities.decodingInfo` (`powerEfficient`) for `decode =
  'hardware'`, at the current profile's size and rate. A codec whose WHEP
  negotiation fails, or that never shows a frame, is skipped for the
  session (`sessionStorage`), unless it is the last offered. Checked in
  production: a browser with AV1 gets it, one without gets H.264, and a
  failed AV1 negotiation falls back to H.264.
- **`h264_profile`** became `transcode.codecs.h264.profile`.
- **`examples/sintonia.sh`** defaults to `SINTONIA_HWACCEL=auto`: it gives
  the container the NVIDIA GPUs when Docker has the NVIDIA runtime, and
  `/dev/dri` when it exists, so a first run works on any host.
- **Production** runs this build with `[transcode.codecs.av1] encode =
  'software'`, `decode = 'any'` until the card is installed.
