# Quality profiles

Status: **proposal, not implemented**. Stacked on `features/mute-unmute`.

Today the output quality is one server-wide setting, `transcode.output`
(`1080p60`, `1080p30` or `720p60`). This plan lets each viewer choose a
quality profile from a gear button in the player, so a phone can watch in
SD while the living room TV watches Full HD at 60 fps.

The configuration is not stable yet: settings that no longer make sense
are removed rather than kept for compatibility.

## Profiles

| Profile | Resolution | Frame rate | Deinterlacing | Default bitrate |
|---|---|---|---|---|
| `480p30` | 854×480 | 30 | frame (one frame per two fields) | 1.5 Mbit/s |
| `720p30` | 1280×720 | 30 | frame | 3 Mbit/s |
| `1080p30` | 1920×1080 | 30 | frame | 5 Mbit/s |
| `1080p60` | 1920×1080 | 60 | field (one frame per field) | 8 Mbit/s |

- A profile is an **upper bound**: a source smaller than the profile (an
  SD service such as 15-UCR SD, 480i) is deinterlaced at its own size and
  not upscaled. The scale filters keep the aspect ratio
  (`force_original_aspect_ratio=decrease`); to verify on each hwaccel.
- Bitrates are starting points, to be checked by eye on the Costa Rica
  channels with the NVENC `p4` preset, as in `docs/spike.md`.
- `720p60` is dropped.
- Every profile caps the frame rate (`-fpsmax`), so a progressive 60 fps
  source is not passed through at 60 fps in a 30 fps profile.

## Names in the UI

The proposed names, such as "Full HD at 60 fps (1080p60)", are clear but
too long for a phone menu. Recommendation: **a short name, with the
details as a second, smaller line**:

```
  SD               480p · 30 fps
  HD               720p · 30 fps
  Full HD          1080p · 30 fps
✓ Full HD 60       1080p · 60 fps
```

- The short names are the ones people know from TV menus and streaming
  apps, and read the same in Spanish (no translation needed).
- "Full HD 60" rather than a separate "60 fps" toggle: four choices, one
  tap.
- The gear button itself shows no text and no badge with the current
  profile: it would add clutter.

## Behaviour

- **Per viewer.** The choice is saved in the browser (`localStorage`), and
  sent with every channel request.
- **Default per platform.** Until the viewer chooses, the page uses the
  configured default for its platform: `phone` when the browser reports a
  mobile device (`navigator.userAgentData.mobile`), or else has only a
  coarse pointer on a small screen; `desktop` otherwise. Tablets count as
  phones. The page decides; the server needs no device detection.
- **Changing profile** restarts the stream at the new profile, like a
  channel change (about a second); the banner shows the channel again.
- **Viewers of one channel at different profiles** get one ffmpeg per
  profile, all fed by the same tuner (the tuner already fans out to one
  ffmpeg per channel). Viewers at the same profile share one, as today.
- **Pre-warming** warms each neighbour at the profile of the viewer it is
  warmed for, so Up/Down stays quick after changing profile.
- **Streams** of a profile nobody watches any more idle out as today
  (`streams.idle_timeout`).

## Configuration

```toml
[transcode]
# Profiles offered in the quality menu; one profile hides the menu.
profiles = ['480p30', '720p30', '1080p30', '1080p60']

# Profile for a viewer who has not chosen one yet, by platform.
[transcode.defaults]
desktop = '1080p60'
phone = '720p30'

# Video bitrate of each profile.
[transcode.bitrates]
480p30 = '1.5M'
720p30 = '3M'
1080p30 = '5M'
1080p60 = '8M'
```

- All optional, with the defaults shown; `[transcode.bitrates]` lists
  only the profiles to change.
- `transcode.profiles` lets a host without a capable GPU offer fewer (CPU
  transcoding at 1080p60 takes more than a core per channel).
- Removed: `transcode.output` (replaced by `[transcode.defaults]`) and
  `transcode.video_bitrate` (replaced by `[transcode.bitrates]`).
- Validation: profile names must be among the four, and the defaults
  among `profiles`.

## Server

- **`transcode.py`**: `OUTPUTS` becomes `PROFILES` (size, frame rate,
  field deinterlacing, default bitrate); `command()` takes the profile.
- **`/api/config`** lists the offered profiles and the defaults.
- **`/api/watch`** accepts `profile` (default: the desktop default),
  validated against the offered profiles.
- **`streams.Manager`**: streams are keyed by `(channel, profile)`;
  MediaMTX paths become `ch-6-1-1080p60`. The state API reports each
  stream's profile, so the signal details can show it.

## UI

- **Gear button** at the bottom right, between the speaker and fullscreen
  buttons (right to left: fullscreen, quality, sound), fading with the
  other controls.
- **Menu**: a small popover above the gear, one row per profile (short
  name, details, a check on the current one). It closes on a choice, a
  tap outside, or Escape, and the controls do not fade while it is open.
  On phones in portrait the player is short (about 220 px), so the menu
  may extend below the player over the channel list.
- **Keyboard**: Q opens the menu; Up/Down move in it while open (instead
  of changing channel), Enter chooses.
- **Accessibility**: the gear is a button with an `aria-label` ("Quality
  (Q)", "Calidad (Q)"), the menu a `menu` with `menuitemradio` rows.

## Risks

- **NVENC sessions.** Consumer NVIDIA GPUs allow a limited number of
  simultaneous encodes: 12 since driver 591.44 (late 2025), 8 before.
  Four tuners, two profiles each, and pre-warming could reach it. Mitigation: count
  sessions, and pre-warm only when one is spare; the start-up check could
  report the limit.
- **GPU memory.** Each ffmpeg uses about 300 MB of VRAM; more streams use
  more, which matters on a GPU shared with other workloads.

## Steps

1. `transcode.py`: profiles, aspect-preserving scaling without upscaling,
   bitrates; tests of the commands for every hwaccel.
2. Configuration: `profiles`, `defaults`, `bitrates`; tests.
3. Server: `/api/config`, `/api/watch`, streams and paths keyed by
   profile, pre-warming; tests.
4. UI: gear, menu, keyboard, storage; translations.
5. Verification on the TBS6814: each profile on an HD and an SD channel,
   two viewers at different profiles, switching while pre-warmed, NVENC
   session count; screenshots on desktop and phone.
6. Docs: README (configuration, use), `docs/plan.md`.

## Decisions

- Menu names: short name and a detail line (above).
- No badge on the gear.
- `720p60` dropped; `transcode.output` and `transcode.video_bitrate`
  removed.
- Defaults per platform (`desktop`, `phone`).

## Implementation notes

- **Frame-rate cap** is `-fpsmax 30000/1001` or `60000/1001`, the NTSC
  rates broadcasts use: a cap of exactly 30 thinned 29.97 fps sources.
  Checked with jellyfin-ffmpeg 8.1.3 on captures: an interlaced 29.97 fps
  source and a progressive 60 fps one give 29.97 or 59.94 fps, and
  854×480, 1280×720 or 1920×1080, with NVENC and libx264.
- **Paths** are `ch-<number>-<profile>`; streams carry a `key`,
  `(number, profile)`, used by the manager, the back-off and pre-warming.
  The tuner snapshot lists each channel once.
- **Pre-warming** warms each anchor's neighbours at the anchor's profile:
  two viewers at different profiles warm both. A viewer who switches
  profile leaves the old profile's streams to the idle timeout, like a
  channel change.
- **Phone detection**: `navigator.userAgentData.mobile`, or no fine
  pointer at all; otherwise a coarse primary pointer and no fine one.
- **Menu** is `position: fixed` and placed by script against the viewport,
  above the gear or, without room (phones in portrait), below it. The
  gear sits next to the fullscreen button, so it stays put while the
  "Tap to turn the sound on" hint hides the speaker button; on phones the
  hint covers it, so it hides too.
- The text key is `profile`: `quality` already names the signal levels.
- **Not done**: an NVENC session budget. Two profiles on four tuners with
  pre-warming reach about 8 sessions; the limit is 12 on current GeForce
  drivers. A cap on pre-warmed streams can come later if needed.
