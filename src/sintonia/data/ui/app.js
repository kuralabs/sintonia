/*
 * Copyright (C) 2026 KuraLabs S.R.L.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

import { WhepSession } from './whep.js';

const TEXT = {
    en: {
        unmute: 'Tap to turn the sound on',
        mute: 'Mute (M)',
        soundOn: 'Turn the sound on (M)',
        profile: 'Quality (Q)',
        fullscreen: 'Fullscreen (F)',
        channels: 'Channels (P)',
        details: 'Signal details (I)',
        quality: ['No signal', 'Poor signal', 'Fair signal', 'Good signal',
                  'Excellent signal'],
        errors: 'errors',
        idle: 'idle',
        tuning: 'tuning',
        nolock: 'no signal',
        error: 'error',
        noSignal: 'No signal',
        noChannels: 'No channels configured',
        retry: 'Connection lost, retrying…',
        offline: 'Server unreachable, retrying…',
        video: 'Video',
        cpu: 'CPU',
        cannotPlay: 'This browser cannot play any of the video formats '
            + 'this server offers',
    },
    es: {
        unmute: 'Toque para activar el sonido',
        mute: 'Silenciar (M)',
        soundOn: 'Activar el sonido (M)',
        profile: 'Calidad (Q)',
        fullscreen: 'Pantalla completa (F)',
        channels: 'Canales (P)',
        details: 'Detalles de la señal (I)',
        quality: ['Sin señal', 'Señal mala', 'Señal regular', 'Señal buena',
                  'Señal excelente'],
        errors: 'errores',
        idle: 'libre',
        tuning: 'sintonizando',
        nolock: 'sin señal',
        error: 'error',
        noSignal: 'Sin señal',
        noChannels: 'No hay canales configurados',
        retry: 'Se perdió la conexión, reintentando…',
        offline: 'No se alcanza el servidor, reintentando…',
        video: 'Vídeo',
        cpu: 'CPU',
        cannotPlay: 'Este navegador no puede reproducir ninguno de los '
            + 'formatos de vídeo que ofrece este servidor',
    },
};

// Quality profiles: a short name, the details, and the largest picture.
// The names read the same in Spanish.
const PROFILES = {
    '480p30': ['SD', '480p · 30 fps', 854, 480, 30],
    '720p30': ['HD', '720p · 30 fps', 1280, 720, 30],
    '1080p30': ['Full HD', '1080p · 30 fps', 1920, 1080, 30],
    '1080p60': ['Full HD 60', '1080p · 60 fps', 1920, 1080, 60],
};

// Video codecs: WebRTC MIME type and display name.
const CODECS = {
    av1: ['video/AV1', 'AV1'],
    h264: ['video/H264', 'H.264'],
};

const LANG = navigator.language.toLowerCase().startsWith('es') ? 'es' : 'en';
const T = TEXT[LANG];

const STORE = 'sintonia.';
const TUNE_DELAY_MS = 250;   // let quick Up/Down presses settle
const BANNER_MS = 3500;
const IDLE_MS = 2500;
const RETRY_MS = 2000;
const SWIPE_PX = 60;

const $ = (id) => document.getElementById(id);
const player = $('player');
const video = $('video');

const state = {
    channels: [],
    index: -1,
    session: null,
    generation: 0,
    server: { tuners: [], streams: [] },
    profiles: [],
    profile: null,
    // Offered codecs, best first ({name, decode}), and the one in use.
    codecs: [],
    codec: null,
    // The current stream has shown a frame.
    played: false,
};

function load(key, fallback) {
    try {
        const value = localStorage.getItem(STORE + key);
        return value === null ? fallback : JSON.parse(value);
    } catch {
        return fallback;
    }
}

function save(key, value) {
    try {
        localStorage.setItem(STORE + key, JSON.stringify(value));
    } catch {
        // Private mode or storage disabled: nothing to remember then.
    }
}

/* Text ----------------------------------------------------------------- */

function translate() {
    document.documentElement.lang = LANG;
    for (const node of document.querySelectorAll('[data-i18n]')) {
        node.textContent = T[node.dataset.i18n];
    }
    for (const node of document.querySelectorAll('[data-i18n-label]')) {
        const text = T[node.dataset.i18nLabel];
        node.setAttribute('aria-label', text);
        node.title = text;
    }
}

/* Banner, messages ------------------------------------------------------ */

let bannerTimer = null;

function showBanner(channel, busy) {
    const banner = $('banner');
    $('banner-number').textContent = channel.number;
    $('banner-name').textContent = channel.name;
    $('spinner').hidden = !busy;
    banner.classList.remove('fading');
    banner.hidden = false;
    clearTimeout(bannerTimer);
    if (!busy) {
        bannerTimer = setTimeout(() => {
            banner.classList.add('fading');
            bannerTimer = setTimeout(() => { banner.hidden = true; }, 600);
        }, BANNER_MS);
    }
}

function showMessage(text) {
    $('message').textContent = text || '';
    $('message').hidden = !text;
}

let toastTimer = null;

function showToast(text) {
    const toast = $('toast');
    toast.textContent = text;
    toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toast.hidden = true; }, 4000);
}

/* Channel list ---------------------------------------------------------- */

function renderChannels() {
    const list = $('channels');
    list.replaceChildren();
    state.channels.forEach((channel, index) => {
        const item = document.createElement('li');
        const button = document.createElement('button');
        button.type = 'button';
        button.dataset.index = index;
        const number = document.createElement('span');
        number.className = 'number';
        number.textContent = channel.number;
        const name = document.createElement('span');
        name.className = 'name';
        name.textContent = channel.name;
        const live = document.createElement('span');
        live.className = 'live';
        button.append(number, name, live);
        button.addEventListener('click', () => select(index));
        item.append(button);
        list.append(item);
    });
}

function markCurrent() {
    for (const button of $('channels').querySelectorAll('button')) {
        const current = Number(button.dataset.index) === state.index;
        button.setAttribute('aria-current', String(current));
        if (current) {
            button.scrollIntoView({ block: 'nearest' });
        }
    }
}

// The streams of each channel: one per quality profile being watched.
function streamsByNumber(streams) {
    const byNumber = new Map();
    for (const stream of streams) {
        byNumber.set(stream.number,
                     [...(byNumber.get(stream.number) || []), stream]);
    }
    return byNumber;
}

// The stream this viewer watches: the current channel, at its profile.
function currentStream(byNumber) {
    const current = state.channels[state.index];
    return current && (byNumber.get(current.number) || [])
        .find((s) => s.profile === state.profile && s.codec === state.codec);
}

function renderServerState() {
    const { tuners, streams } = state.server;
    const byNumber = streamsByNumber(streams);
    for (const button of $('channels').querySelectorAll('button')) {
        const channel = state.channels[Number(button.dataset.index)];
        const found = byNumber.get(channel.number) || [];
        const on = found.some((s) => !s.prewarm);
        const live = button.querySelector('.live');
        live.classList.toggle('on', on);
        live.classList.toggle('warm', !on && found.length > 0);
    }

    renderSignal(tuners, byNumber);

    // "No signal" when the current channel's tuner lost its lock.
    const stream = currentStream(byNumber);
    const tuner = stream && tuners.find((t) => t.adapter === stream.tuner);
    if (tuner && tuner.state === 'nolock') {
        showMessage(T.noSignal);
    } else if ($('message').textContent === T.noSignal) {
        showMessage('');
    }
}

/* Signal ---------------------------------------------------------------- */

// Signal quality of a tuner, 0 (no signal) to 4, or null when unknown
// (idle, still tuning). Corrupt packets matter most: they are what makes
// the picture break up; a low C/N warns of a signal close to failing.
function quality(tuner) {
    if (!tuner || tuner.state === 'idle' || tuner.state === 'tuning') {
        return null;
    }
    if (tuner.state !== 'locked') {
        return 0;
    }
    const { errors, cnr_db: cnr } = tuner;
    if (errors !== null && errors >= 0.05) {
        return 1;
    }
    if ((errors !== null && errors > 0.001) || (cnr !== null && cnr < 10)) {
        return 2;
    }
    return cnr !== null && cnr < 18 ? 3 : 4;
}

function percent(share) {
    return `${(share * 100).toFixed(share && share < 0.1 ? 1 : 0)}%`;
}

function describe(tuner) {
    if (tuner.state !== 'locked') {
        return T[tuner.state] || tuner.state;
    }
    const parts = [];
    if (tuner.signal_dbm !== null) {
        parts.push(`${tuner.signal_dbm} dBm`);
    }
    if (tuner.cnr_db !== null) {
        parts.push(`C/N ${tuner.cnr_db} dB`);
    }
    if (tuner.errors !== null) {
        parts.push(`${percent(tuner.errors)} ${T.errors}`);
    }
    return parts.join(' · ');
}

function renderSignal(tuners, byNumber) {
    const current = state.channels[state.index];
    const stream = currentStream(byNumber);
    const tuner = stream && tuners.find((t) => t.adapter === stream.tuner);
    const level = quality(tuner);
    $('bars').dataset.level = level === null ? '' : level;
    $('signal-text').textContent = level === null
        ? (tuner ? T[tuner.state] : '') : T.quality[level];

    // Details: what this viewer gets, then every tuner, what it carries
    // and how well it receives.
    const rows = [];
    if (stream) {
        const row = document.createElement('li');
        row.className = 'video';
        const name = document.createElement('b');
        name.textContent = T.video;
        const text = document.createElement('span');
        text.textContent = [
            (CODECS[stream.codec] || [null, stream.codec])[1],
            (PROFILES[stream.profile] || [stream.profile])[0],
            ...(stream.cpu ? [T.cpu] : []),
        ].join(' · ');
        row.append(name, text);
        rows.push(row);
    }
    $('tuners').replaceChildren(...rows, ...tuners.map((t) => {
        const row = document.createElement('li');
        row.className = t.state;
        const name = document.createElement('b');
        name.textContent = `T${t.adapter}`;
        const channels = document.createElement('span');
        channels.className = 'carries';
        for (const number of t.channels) {
            const item = document.createElement('span');
            item.textContent = number;
            if (current && number === current.number) {
                item.className = 'watching';
            } else if ((byNumber.get(number) || []).every((s) => s.prewarm)) {
                item.className = 'warm';
            }
            channels.append(item);
        }
        const stats = document.createElement('span');
        stats.className = 'stats';
        stats.textContent = describe(t);
        row.append(name, channels, stats);
        return row;
    }));
}

function toggleDetails(open) {
    const details = $('tuners');
    details.hidden = open === undefined ? !details.hidden : !open;
    $('signal').setAttribute('aria-expanded', String(!details.hidden));
    save('details', !details.hidden);
}

/* Tuning ---------------------------------------------------------------- */

let tuneTimer = null;

function select(index) {
    if (!state.channels.length) {
        return;
    }
    const count = state.channels.length;
    state.index = ((index % count) + count) % count;
    const channel = state.channels[state.index];
    save('channel', channel.number);
    markCurrent();
    renderServerState();
    showBanner(channel, true);
    showMessage('');
    clearTimeout(tuneTimer);
    tuneTimer = setTimeout(() => tune(channel), TUNE_DELAY_MS);
}

async function tune(channel) {
    const generation = ++state.generation;
    if (state.session) {
        state.session.stop();
        state.session = null;
    }
    state.played = false;
    try {
        const codec = await chooseCodec();
        if (generation !== state.generation) {
            return;
        }
        if (!codec) {
            throw new Error(T.cannotPlay);
        }
        state.codec = codec;
        const response = await fetch('/api/watch', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                channel: channel.number, profile: state.profile, codec,
            }),
        });
        const body = await response.json();
        if (generation !== state.generation) {
            return;
        }
        if (!response.ok) {
            throw new Error(body.error || response.statusText);
        }
        const session = new WhepSession(video);
        session.onfailure = () => {
            if (generation !== state.generation) {
                return;
            }
            // Never showed a frame: try the next codec, if any.
            if (!state.played && codecFailed(codec)) {
                select(state.index);
                return;
            }
            showMessage(T.retry);
            setTimeout(() => select(state.index), RETRY_MS);
        };
        state.session = session;
        try {
            await session.play(body.whep);
        } catch (error) {
            // The browser and MediaMTX could not agree on the codec.
            if (generation === state.generation && codecFailed(codec)) {
                select(state.index);
                return;
            }
            throw error;
        }
        if (generation !== state.generation) {
            session.stop();
        }
    } catch (error) {
        if (generation === state.generation) {
            $('spinner').hidden = true;
            // Do not leave the previous channel's picture under the error.
            video.srcObject = null;
            showMessage(String(error.message || error));
        }
    }
}

video.addEventListener('playing', () => {
    state.played = true;
    const channel = state.channels[state.index];
    if (channel) {
        showBanner(channel, false);
        showMessage('');
    }
    requestWakeLock();
});

/* Sound ----------------------------------------------------------------- */

/*
 * Browsers only autoplay muted video, so the page starts muted. The first
 * gesture turns the sound on, unless the viewer muted it on purpose: that
 * choice is remembered, and only the sound button (or M) undoes it.
 */
let wantSound = !load('muted', false);

function setSound(on) {
    wantSound = on;
    save('muted', !on);
    video.muted = !on;
    if (on) {
        video.play().catch(() => {});
    }
    renderSound();
}

function toggleSound() {
    // Muted by the browser, not the viewer: this turns the sound on.
    setSound(video.muted);
}

/* Any gesture on the page allows sound: turn it on if wanted. */
function soundGesture() {
    if (wantSound && video.muted) {
        setSound(true);
    }
}

function renderSound() {
    // While the hint shows, it is the sound control: on phones the button
    // would sit under it.
    const hint = video.muted && wantSound;
    $('unmute').hidden = !hint;
    const button = $('sound');
    button.hidden = hint;
    $('quality').classList.toggle('covered', hint);
    button.classList.toggle('muted', video.muted);
    const text = video.muted ? T.soundOn : T.mute;
    button.setAttribute('aria-label', text);
    button.title = text;
}

video.addEventListener('volumechange', renderSound);

/* Codec ----------------------------------------------------------------- */

// Codecs that failed in this browser, this session: they are skipped.
function failedCodecs() {
    try {
        return JSON.parse(sessionStorage.getItem(`${STORE}failedCodecs`))
            || [];
    } catch {
        return [];
    }
}

// A codec failed to play: skip it from now on, unless it is the last one
// offered (nothing to fall back to). Returns whether to try another.
function codecFailed(codec) {
    const last = state.codecs[state.codecs.length - 1];
    if (!last || codec === last.name) {
        return false;
    }
    const failed = failedCodecs();
    if (!failed.includes(codec)) {
        failed.push(codec);
        sessionStorage.setItem(`${STORE}failedCodecs`,
                               JSON.stringify(failed));
    }
    return true;
}

// Whether this browser decodes a codec as the server asks: at all
// ('any'), or in hardware ('hardware'), at the current profile.
async function decodes(codec) {
    const [mime] = CODECS[codec.name] || [];
    const capabilities = window.RTCRtpReceiver?.getCapabilities?.('video');
    if (!mime || !capabilities?.codecs.some(
        (c) => c.mimeType.toLowerCase() === mime.toLowerCase(),
    )) {
        return false;
    }
    if (codec.decode !== 'hardware') {
        return true;
    }
    const [, , width, height, framerate] = PROFILES[state.profile]
        || PROFILES['1080p60'];
    try {
        const info = await navigator.mediaCapabilities.decodingInfo({
            type: 'webrtc',
            video: { contentType: mime, width, height, framerate,
                     bitrate: 5000000 },
        });
        return info.supported && info.powerEfficient;
    } catch {
        // No way to tell: not known to be in hardware.
        return false;
    }
}

// The best codec this browser decodes as asked, or null.
async function chooseCodec() {
    const failed = failedCodecs();
    for (const codec of state.codecs) {
        if (!failed.includes(codec.name) && await decodes(codec)) {
            return codec.name;
        }
    }
    return null;
}

/* Quality --------------------------------------------------------------- */

// Phones and tablets: the browser says so, or there is only a touch
// screen to point with.
function isPhone() {
    if (navigator.userAgentData) {
        return navigator.userAgentData.mobile
            || !matchMedia('(any-pointer: fine)').matches;
    }
    return matchMedia('(pointer: coarse)').matches
        && !matchMedia('(any-pointer: fine)').matches;
}

function setupQuality(config) {
    state.profiles = config.profiles;
    const saved = load('profile', null);
    const fallback = config.defaults[isPhone() ? 'phone' : 'desktop'];
    state.profile = state.profiles.includes(saved) ? saved : fallback;
    // One profile: nothing to choose.
    $('quality').hidden = state.profiles.length < 2;
    $('quality-menu').setAttribute('aria-label', T.profile);
    $('quality-menu').replaceChildren(...state.profiles.map((profile) => {
        const [name, detail] = PROFILES[profile] || [profile, ''];
        const item = document.createElement('button');
        item.type = 'button';
        item.setAttribute('role', 'menuitemradio');
        item.dataset.profile = profile;
        const label = document.createElement('span');
        label.className = 'quality-name';
        label.textContent = name;
        const small = document.createElement('span');
        small.className = 'quality-detail';
        small.textContent = detail;
        item.append(label, small);
        item.addEventListener('click', () => chooseProfile(profile));
        return item;
    }));
    renderQuality();
}

function renderQuality() {
    for (const item of $('quality-menu').children) {
        item.setAttribute('aria-checked',
                          String(item.dataset.profile === state.profile));
    }
}

function qualityOpen() {
    return !$('quality-menu').hidden;
}

// The menu is placed against the viewport: above the gear when there is
// room, else below it (phones in portrait, where the player is short).
function placeQualityMenu() {
    const menu = $('quality-menu');
    const gear = $('quality').getBoundingClientRect();
    const gap = 8;
    menu.style.right = `${window.innerWidth - gear.right}px`;
    const height = menu.offsetHeight;
    if (gear.top - gap - height >= 0) {
        menu.style.top = `${gear.top - gap - height}px`;
    } else {
        menu.style.top = `${gear.bottom + gap}px`;
    }
}

function toggleQuality(open) {
    const menu = $('quality-menu');
    const show = open === undefined ? menu.hidden : open;
    if (show === qualityOpen()) {
        return;
    }
    menu.hidden = !show;
    $('quality').setAttribute('aria-expanded', String(show));
    if (show) {
        placeQualityMenu();
        menu.querySelector('[aria-checked="true"]')?.focus();
    }
    wake();
}

function chooseProfile(profile) {
    toggleQuality(false);
    if (profile === state.profile) {
        return;
    }
    state.profile = profile;
    save('profile', profile);
    renderQuality();
    // Like a channel change: the stream starts again at the new profile.
    select(state.index);
}

// Up/Down in the open menu move between profiles.
function moveInQuality(step) {
    const items = [...$('quality-menu').children];
    const index = items.indexOf(document.activeElement);
    const next = index < 0 ? 0
        : (index + step + items.length) % items.length;
    items[next].focus();
}

/* Fullscreen, pane, idle controls --------------------------------------- */

async function toggleFullscreen() {
    if (document.fullscreenElement) {
        await document.exitFullscreen();
        return;
    }
    await player.requestFullscreen({ navigationUI: 'hide' });
    // Phones: watch in landscape. Fails harmlessly elsewhere.
    screen.orientation?.lock?.('landscape').catch(() => {});
}

function togglePane() {
    const collapsed = document.body.classList.toggle('pane-collapsed');
    save('paneCollapsed', collapsed);
}

let idleTimer = null;

function wake() {
    player.classList.remove('idle');
    clearTimeout(idleTimer);
    idleTimer = setTimeout(() => {
        // Not while the quality menu is open.
        if (!qualityOpen()) {
            player.classList.add('idle');
        }
    }, IDLE_MS);
}

/* Screen wake lock: keep the phone's screen on while watching. */
let wakeLock = null;

async function requestWakeLock() {
    if (!('wakeLock' in navigator) || wakeLock
            || document.visibilityState !== 'visible') {
        return;
    }
    try {
        wakeLock = await navigator.wakeLock.request('screen');
        wakeLock.addEventListener('release', () => { wakeLock = null; });
    } catch {
        wakeLock = null;
    }
}

document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && !video.paused) {
        requestWakeLock();
    }
});

/* Input ----------------------------------------------------------------- */

document.addEventListener('keydown', (event) => {
    if (event.altKey || event.ctrlKey || event.metaKey) {
        return;
    }
    if (qualityOpen()) {
        // Enter and Space choose the focused profile (it is a button).
        const keys = {
            ArrowUp: () => moveInQuality(-1),
            ArrowDown: () => moveInQuality(1),
            Escape: () => toggleQuality(false),
            q: () => toggleQuality(false),
            Q: () => toggleQuality(false),
        };
        if (keys[event.key]) {
            event.preventDefault();
            keys[event.key]();
            wake();
        }
        return;
    }
    let handled = true;
    switch (event.key) {
        case 'ArrowUp':
            select(state.index - 1);
            break;
        case 'ArrowDown':
            select(state.index + 1);
            break;
        case 'f':
        case 'F':
            toggleFullscreen();
            break;
        case 'p':
        case 'P':
            togglePane();
            break;
        case 'm':
        case 'M':
            toggleSound();
            break;
        case 'i':
        case 'I':
            toggleDetails();
            break;
        case 'q':
        case 'Q':
            if (!$('quality').hidden) {
                toggleQuality(true);
            }
            break;
        default:
            handled = false;
    }
    if (handled) {
        event.preventDefault();
        soundGesture();
        wake();
    }
});

let touchStart = null;

player.addEventListener('touchstart', (event) => {
    const touch = event.changedTouches[0];
    touchStart = { x: touch.clientX, y: touch.clientY };
}, { passive: true });

player.addEventListener('touchend', (event) => {
    if (!touchStart) {
        return;
    }
    const touch = event.changedTouches[0];
    const dx = touch.clientX - touchStart.x;
    const dy = touch.clientY - touchStart.y;
    touchStart = null;
    if (Math.abs(dy) > SWIPE_PX && Math.abs(dy) > 2 * Math.abs(dx)) {
        // Swipe up for the next channel, like scrolling a list.
        select(state.index + (dy < 0 ? 1 : -1));
    }
    // Buttons handle sound themselves: the sound button would otherwise
    // turn it on here and off again on its click.
    if (!event.target.closest('button')) {
        soundGesture();
    }
    wake();
}, { passive: true });

player.addEventListener('mousemove', wake);
player.addEventListener('click', (event) => {
    if (event.target === video) {
        soundGesture();
    }
    wake();
});
player.addEventListener('dblclick', (event) => {
    if (event.target === video) {
        toggleFullscreen();
    }
});
$('unmute').addEventListener('click', () => setSound(true));
$('sound').addEventListener('click', toggleSound);
$('quality').addEventListener('click', () => toggleQuality());
// A tap or click anywhere else closes the quality menu.
document.addEventListener('pointerdown', (event) => {
    if (qualityOpen() && !event.target.closest('#quality-menu, #quality')) {
        toggleQuality(false);
    }
});
window.addEventListener('resize', () => {
    if (qualityOpen()) {
        placeQualityMenu();
    }
});
$('fullscreen').addEventListener('click', toggleFullscreen);
$('pane-toggle').addEventListener('click', togglePane);
$('signal').addEventListener('click', () => toggleDetails());

/* Server events --------------------------------------------------------- */

function connectEvents() {
    const events = new EventSource('/api/events');
    events.addEventListener('state', (event) => {
        state.server = JSON.parse(event.data);
        renderServerState();
        if ($('message').textContent === T.offline) {
            showMessage('');
        }
    });
    events.addEventListener('notice', (event) => {
        const notice = JSON.parse(event.data);
        const current = state.channels[state.index];
        if (current && notice.channel === current.number
                && (!notice.profile || notice.profile === state.profile)
                && (!notice.codec || notice.codec === state.codec)) {
            showToast(notice.message);
            // Our tuner was taken: get the channel back on another one.
            setTimeout(() => select(state.index), 500);
        }
    });
    events.addEventListener('error', () => {
        if (events.readyState === EventSource.CLOSED) {
            showMessage(T.offline);
            setTimeout(connectEvents, RETRY_MS);
        }
    });
}

/* Start ----------------------------------------------------------------- */

async function start() {
    translate();
    try {
        // The tuner selector is gone: forget a tuner chosen with it.
        localStorage.removeItem(`${STORE}tuner`);
    } catch {
        // Storage disabled.
    }
    if (load('paneCollapsed', false)) {
        document.body.classList.add('pane-collapsed');
    }

    let config;
    try {
        config = await (await fetch('/api/config')).json();
    } catch {
        showMessage(T.offline);
        setTimeout(start, RETRY_MS);
        return;
    }
    state.channels = config.channels;
    renderChannels();
    setupQuality(config);
    state.codecs = config.codecs || [];

    toggleDetails(load('details', false));

    connectEvents();
    wake();
    renderSound();

    if (!state.channels.length) {
        showMessage(T.noChannels);
        return;
    }
    const last = load('channel', null);
    const index = state.channels.findIndex((c) => c.number === last);
    select(index >= 0 ? index : 0);
}

start();
