// node --test tests/record.test.cjs
// Exercise record.js against an isolated demo event/transport simulator.
// No HLAE, installed game, or network connection required.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const script = fs.readFileSync(path.join(__dirname, "../framesift/record.js"), "utf8");
const viewer = "76561198012345678";
const enemy = "76561198012345679"; // Rounding either ID to Number loses identity.
const absent = "76561198012345680";
const first = { output: "C:/test path/clip0", start: 500, end: 503, pov: viewer, enemies: [enemy, absent] };
const second = { output: "C:/test path/clip1", start: 500, end: 502, pov: enemy, enemies: [viewer] };
const nextTurn = () => new Promise(resolve => setImmediate(resolve));

function event() {
    const handlers = new Map();
    return {
        on: (key, fn) => handlers.set(key, fn),
        off: key => handlers.delete(key),
        emit: e => [...handlers.values()].forEach(fn => fn(e)),
        count: () => handlers.size,
    };
}

async function harness(override = {}) {
    const plan = {
        demo: "C:/replays/match.dem", url: "ws://127.0.0.1:9999/nonce-_-1",
        fps: 64, quit: true, jobs: [first, second], ...override,
    };
    const commands = [], packets = [], warnings = [], dropped = [];
    const state = { playing: true, file: "C:\\replays\\MATCH.DEM", tick: 0, observed: 123, mode: 2 };
    const events = { recordStart: event(), recordEnd: event(), cViewRenderSetupView: event() };
    const entities = new Map();
    function player(id, slot, handle, team) {
        const c = {
            isPlayerController: () => true, getSteamId: () => BigInt(id),
            getPlayerPawnHandle: () => handle,
        };
        const pawn = {
            isPlayerPawn: () => true, getPlayerControllerHandle: () => slot,
            getHealth: () => 100, getTeam: () => team, getOrigin: () => [1, 2, 0],
            getRenderEyeOrigin: () => [1, 2, 65],
            getAttachment: name => {
                if (name === "weapon_hand_r") return { position: { x: 1, y: 4, z: 40 } };
                if (name === "eyes") return { position: { x: NaN, y: 0, z: 0 } };
                return null;
            },
        };
        entities.set(slot, c);
        entities.set(handle & 0x7fff, pawn);
        return pawn;
    }
    player(viewer, 1, 123, 2);
    player(enemy, 3, 4000000178, 3);
    entities.set(100, {
        getObserverTargetHandle: () => state.observed, getObserverMode: () => state.mode,
    });
    let pending, busy = false;
    function receive(msg) {
        assert.ok(pending, "expected one pending socket read");
        const resolve = pending;
        pending = null;
        resolve(msg);
    }
    const ws = {
        in: {
            next: () => new Promise(resolve => {
                assert.ok(!pending, "concurrent reads");
                pending = resolve;
            }),
            drop: () => dropped.push("in"),
        },
        out: {
            async send(s) {
                assert.equal(busy, false, "concurrent sends");
                busy = true;
                await Promise.resolve();
                packets.push(JSON.parse(s));
                busy = false;
            },
            async close() { if (pending) receive(null); },
            drop: () => dropped.push("out"),
        },
    };
    const mirv = {
        events, connect_async: async () => ws,
        exec: command => commands.push(command), warning: text => warnings.push(text),
        isPlayingDemo: () => state.playing, getDemoFilePath: () => state.file,
        resolveGamePath: s => s, isDemoPaused: () => !!state.paused,
        getDemoTick: () => Math.floor(state.tick), getDemoTime: () => state.tick / 64,
        getEntityFromIndex: i => entities.get(i) || null,
        getEntityFromSplitScreenPlayer: () => ({ getPlayerPawnHandle: () => 100 }),
        isHandleValid: h => h !== 0xffffffff, getHandleEntryIndex: h => h & 0x7fff,
    };
    function render(tick) {
        state.tick = tick;
        events.cViewRenderSetupView.emit({
            currentView: { x: 1, y: 2, z: 66, rX: 6, rY: -7, rZ: 1, fov: 90 },
            width: 1280, height: 720,
        });
    }
    const context = vm.createContext({ FRAMESIFT: plan, mirv });
    vm.runInContext(script, context);
    await nextTurn();
    return { plan, state, packets, warnings, commands, dropped, context,
        events, entities, render, receive, player };
}

function start(h, index = 0) {
    h.render(10);
    h.render(372);
    h.render(485);
    assert.equal(h.commands.at(-1), "mirv_streams record start");
    const takeFolder = h.plan.jobs[index].output + "\\take0000";
    h.events.recordStart.emit({ takeFolder });
}

async function end(h) {
    assert.deepEqual(h.commands.slice(-2), ["mirv_streams record end", "demo_pause"]);
    h.events.recordEnd.emit({});
    await nextTurn();
    assert.equal(h.packets.at(-1).type, "end");
}

test("same-frame metadata, named FFV1 matte passes, backpressure and reversed POV", async () => {
    const h = await harness();
    assert.equal(h.commands[0], 'playdemo "C:/replays/match.dem"');
    start(h);
    assert.ok(h.commands.includes('mirv_streams edit body0 actionFilter addEx "handle=4000000178" action=draw'));
    assert.ok(h.commands.includes('mirv_streams edit head actionFilter addEx "name=\\*characters/models/\\*balaclava\\*" action=draw'));
    assert.ok(h.commands.includes("mirv_streams edit rgb capture beforeUi"));
    assert.ok(h.commands.includes("mirv_streams edit body1 playersAction zOnly"));
    assert.ok(!h.commands.some(cmd => cmd.includes("edit body1 actionFilter")));
    assert.ok(h.commands.includes('mirv_streams settings edit fsAlpha path "{STREAM_PATH}\\video.mkv"'));
    const encoders = h.commands.filter(s => s.startsWith("mirv_streams settings add ffmpegEx"));
    assert.equal(encoders.length, 3);
    for (const s of encoders) {
        assert.match(s, /-c:v ffv1/);
        assert.match(s, /\{QUOTE\}\{AFX_OUTPUT_FILE\}\{QUOTE\}/);
    }
    assert.match(encoders[1], /-vf alphaextract -pix_fmt gray/);
    h.render(499.25);
    h.render(500.25);
    h.render(501.25);
    h.render(502.25);
    h.render(503.25);
    await end(h);
    assert.deepEqual(h.packets[0].streams, ["rgb", "body0", "body1", "head", "viewmodel",
        "particlesblack", "particleswhite"]);
    assert.deepEqual(h.packets.map(p => p.type), ["start", ...Array(5).fill("frame"), "end"]);
    assert.deepEqual(h.packets.slice(1, 6).map(p => p.valid), [false, true, true, true, false]);
    assert.deepEqual(h.packets[2], {
        type: "frame", job: 0, index: 1, tick: 500.25, demoTick: 500, fraction: 0.25, valid: true,
        eye: [1, 2, 66], angles: [6, -7, 1], fov: 90, width: 1280, height: 720,
        subjects: [{ eye: [1, 2, 65], origin: [1, 2, 0], alive: true, handle: 4000000178,
            attachments: { weapon_hand_r: [1, 4, 40] } }, null],
    });
    h.render(504);
    assert.equal(h.commands.filter(s => s.startsWith("demo_gototick ")).length, 1);
    h.state.paused = true;
    h.receive("next");
    await nextTurn();
    assert.ok(h.commands.slice(-4).includes("demo_gototick 372"));
    assert.ok(h.commands.slice(-4).includes("demo_resume"));
    h.render(504);
    h.render(372);
    assert.ok(h.commands.includes("spec_player 3"));
    h.state.observed = 4000000178;
    h.state.paused = false;
    h.render(489);
    assert.equal(h.commands.at(-1), "mirv_streams record start");
    h.events.recordStart.emit({ takeFolder: "C:/test path/clip1/take0000" });
    h.render(500);
    h.render(501);
    h.render(502);
    await end(h);
    assert.deepEqual(h.packets.at(-1), { type: "end", job: 1, frames: 3, validFrames: 2 });
    assert.equal(h.packets.at(-4).subjects[0].handle, 123);
    assert.ok(!h.commands.includes("quit"));
    h.receive("next");
    await nextTurn();
    assert.equal(h.packets.at(-1).type, "done");
    assert.deepEqual(h.warnings, []);
    assert.deepEqual(h.dropped, ["in", "out"]);
    assert.equal(h.commands.at(-1), "quit");
    assert.equal(h.commands.filter(s => s.startsWith("mirv_streams remove ")).length, 13);
    assert.equal(h.commands.filter(s => s.startsWith("mirv_streams settings remove ")).length, 3);
    assert.ok(Object.values(h.events).every(e => e.count() === 0));
});

test("invalid camera and changed handles never label a different player", async () => {
    const h = await harness();
    start(h);
    h.state.mode = 3;
    h.render(500);
    h.state.mode = 2;
    const pawn = h.player(enemy, 3, 4000000178 + 32768, 3);
    h.render(501);
    pawn.getHealth = () => 0;
    h.render(502);
    h.render(503);
    await end(h);
    assert.equal(h.packets[1].valid, false);
    assert.ok(h.packets.slice(1, -1).every(p => p.subjects[0] === null));
    h.receive(null);
    await nextTurn();
    assert.ok(h.warnings[0].includes("disconnected"));
    assert.deepEqual(h.dropped, ["in", "out"]);
});

test("reject unsafe paths, imprecise identities and non-loopback endpoints", async () => {
    for (const options of [{ demo: 'C:/a";echo x;.dem' }, { jobs: [{ ...first, pov: Number(viewer) }] },
        { jobs: [{ ...first, output: "C:/dir\nquit" }] }, { url: "ws://example.org/api" }]) {
        const h = await harness(options);
        assert.equal(h.warnings.length, 1);
        assert.deepEqual(h.commands, []);
        assert.equal(h.events.recordStart.count(), 0);
    }
});

test("a different demo stops recording without driving the new session", async () => {
    const h = await harness();
    start(h);
    h.state.file = "C:/other.dem";
    h.render(500);
    await nextTurn();
    assert.equal(h.packets.at(-1).type, "error");
    assert.ok(h.commands.includes("mirv_streams record end"));
    assert.ok(!h.commands.includes("quit"));
    assert.deepEqual(h.dropped, ["in", "out"]);
});

test("cancelling an active take drops pending metadata and closes the recorder once", async () => {
    const h = await harness();
    start(h);
    h.render(500);
    await nextTurn();
    h.receive(null);
    // One send may already be in flight when the socket close reaches JS.
    for (let n = 1; n <= 10; ++n) h.render(500 + n / 16);
    await nextTurn();
    const received = h.packets.length;
    assert.ok(received >= 2 && received < 12);
    h.render(501);
    await nextTurn();
    assert.equal(h.packets.length, received);
    assert.ok(h.packets.slice(1).every(p => p.type === "frame"));
    assert.equal(h.commands.filter(cmd => cmd === "mirv_streams record end").length, 1);
    assert.equal(h.commands.at(-1), "quit");
    assert.ok(Object.values(h.events).every(e => e.count() === 0));
    assert.deepEqual(h.dropped, ["in", "out"]);
});

test("temporary pauses recover and paused EOF flushes without another camera view", async () => {
    const h = await harness({ jobs: [first] });
    start(h);
    h.render(500.25);
    h.state.paused = true;
    for (let n = 0; n < 8; ++n) h.render(500.25);
    assert.equal(h.commands.at(-1), "demo_resume");
    h.state.paused = false;
    h.render(501.25);
    h.state.paused = true;
    h.render(502.25);
    await end(h);
    assert.deepEqual(h.packets.at(-1), { type: "end", job: 0, frames: 11, validFrames: 3 });
    h.receive("next");
    await nextTurn();
    assert.equal(h.packets.at(-1).type, "done");
    assert.deepEqual(h.warnings, []);
});

test("abandoned demo during processing never seeks a different replay", async () => {
    const h = await harness();
    start(h);
    h.render(502.25);
    h.render(503.25);
    await end(h);
    h.state.file = "C:/another.dem";
    h.receive("next");
    await nextTurn();
    assert.equal(h.packets.at(-1).type, "error");
    assert.equal(h.commands.filter(s => s.startsWith("demo_gototick ")).length, 1);
    assert.ok(!h.commands.includes("quit"));
});

test("seek retries and a manual reload release old listeners and streams", async () => {
    const h = await harness();
    h.render(12);
    for (let n = 0; n < 121; ++n) h.render(1000);
    assert.ok(h.commands.includes("demo_gototick 244"));
    h.render(245);
    h.render(488);
    h.events.recordStart.emit({ takeFolder: "C:/test path/clip0/take0000" });
    h.context["framesift/offline-recorder"]();
    await nextTurn();
    assert.equal(h.commands.filter(s => s === "mirv_streams record end").length, 1);
    assert.ok(!h.commands.includes("quit"));
    assert.equal(h.events.cViewRenderSetupView.count(), 0);
    assert.deepEqual(h.dropped, ["in", "out"]);
});

// Optional integration check. Set FRAMESIFT_TEST_FFMPEG to the packaged
// executable to run all three *actual* command lines on synthetic frames.
const ffmpeg = process.env.FRAMESIFT_TEST_FFMPEG;
test("FFV1 round trip preserves RGB, alpha and particle transmission", { skip: !ffmpeg }, async () => {
    const { spawnSync } = require("node:child_process");
    const h = await harness();
    start(h);
    const root = fs.mkdtempSync(path.join(process.cwd(), "framesift test "));
    const output = path.join(root, "video.mkv");
    function run(args, input) {
        const r = spawnSync(ffmpeg, args, { input, windowsHide: true });
        if (r.error) throw r.error;
        assert.equal(r.status, 0, r.stderr.toString());
        return r.stdout;
    }
    try {
        for (const name of ["fsRgb", "fsAlpha", "fsLight"]) {
            const prefix = 'mirv_streams settings add ffmpegEx ' + name + ' "{QUOTE}{FFMPEG_PATH}{QUOTE} ';
            const options = h.commands.find(s => s.startsWith(prefix)).slice(prefix.length, -1);
            const rgb = name === "fsRgb";
            const args = options.replace("{PIXEL_FORMAT}", rgb ? "bgr24" : "bgra")
                .replace("{WIDTH}x{HEIGHT}", "128x72").replace("{FRAMERATE}", "64.000000")
                .split(" ").map(s => s === "{QUOTE}{AFX_OUTPUT_FILE}{QUOTE}" ? output : s);
            const pixels = 128 * 72 * 5;
            const expected = Buffer.alloc(pixels * (rgb ? 3 : 1));
            const input = Buffer.alloc(pixels * (rgb ? 3 : 4));
            for (let i = 0; i < pixels; ++i) {
                const v = i % 256;
                if (rgb) {
                    input[3*i] = expected[3*i] = v;
                    input[3*i+1] = expected[3*i+1] = (v * 3) % 256;
                    input[3*i+2] = expected[3*i+2] = 255 - v;
                } else {
                    input[4*i] = input[4*i+1] = input[4*i+2] = v;
                    input[4*i+3] = 255 - v;
                    expected[i] = name === "fsAlpha" ? 255 - v : v;
                }
            }
            run(args, input);
            const decoded = run(["-loglevel", "error", "-i", output, "-f", "rawvideo",
                "-pix_fmt", rgb ? "bgr24" : "gray", "pipe:1"]);
            assert.equal(decoded.length, expected.length);
            const mismatch = decoded.findIndex((v, i) => v !== expected[i]);
            assert.equal(mismatch, -1, name + " byte " + mismatch + " got " + decoded[mismatch] +
                " expected " + expected[mismatch]);
            fs.unlinkSync(output);
        }
    } finally {
        h.context["framesift/offline-recorder"]();
        if (fs.existsSync(output)) fs.unlinkSync(output);
        fs.rmdirSync(root);
    }
});
