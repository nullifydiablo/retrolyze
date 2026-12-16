// Offline CS2 demo recorder. Prepend globalThis.RETROLYZE = <plan JSON>;
// and load the resulting absolute .js path with mirv_script_load, in a
// dedicated HLAE 2.193.2+ session. No filesystem or Node APIs are needed.
(function (plan) {
    "use strict";
    const key = "retrolyze/offline-recorder";
    if (globalThis[key]) globalThis[key](); // Cancel an older script on reload.
    const listeners = [], streams = [], settings = [];
    let ws, input, output = Promise.resolve(), stopped = false, opened = false, disconnected = false;
    let phase = "opening", job = 0, clip, seekTick, attempts = 0, waits = 0;
    let slots, handles, povHandle, count, usable, previousTick, stalled;

    function requirePlan(value, why) {
        if (!value) throw new Error(why);
    }

    function localPath(path) {
        return typeof path === "string" && /^[a-z]:[\\/]/i.test(path) &&
            !/[";{}<>|?*\x00-\x1f]/.test(path) && !/[\\/]\.\.[\\/]/.test(path);
    }

    function checkPlan() {
        requirePlan(localPath(plan.demo) && /\.dem$/i.test(plan.demo), "Expected an absolute local .dem path");
        requirePlan(Number.isInteger(plan.fps) && plan.fps > 0 && plan.fps <= 512, "Invalid recording FPS");
        requirePlan(Array.isArray(plan.jobs) && plan.jobs.length, "No clips");
        for (const c of plan.jobs) {
            requirePlan(localPath(c.output), "Invalid clip output folder");
            requirePlan(Number.isInteger(c.start) && Number.isInteger(c.end) &&
                c.start >= 0 && c.end > c.start, "Invalid clip interval");
            requirePlan(Array.isArray(c.enemies), "Missing enemy list");
            const ids = [c.pov].concat(c.enemies);
            requirePlan(ids.every(s => typeof s === "string" && /^[1-9][0-9]{0,19}$/.test(s)) &&
                new Set(ids).size === ids.length, "Expected distinct Steam IDs as decimal strings");
        }
    }

    function pathKey(s) {
        return s.replace(/\\/g, "/").replace(/^\/\/\?\//, "").toLowerCase();
    }

    function requestedDemo() {
        if (!mirv.isPlayingDemo()) return false;
        const path = mirv.getDemoFilePath();
        if (!path) return false;
        const name = /\.dem$/i.test(path) ? path : path + ".dem";
        if (pathKey(name) === pathKey(plan.demo)) return true;
        const resolved = mirv.resolveGamePath(name);
        return !!resolved && pathKey(resolved) === pathKey(plan.demo);
    }

    function listen(event, fn) {
        event.on(key, e => {
            if (!stopped) {
                try { fn(e); } catch (err) { fail(err); }
            }
        });
        listeners.push(event);
    }

    // HLAE permits only one pending operation per socket direction. Encode
    // now, before job or live entity state can change, then flush in order.
    function send(message) {
        const data = JSON.stringify(message);
        output = output.then(() => {
            if (!disconnected) return ws.out.send(data);
        });
        output.catch(connectionLost);
    }

    function ms(line) {
        mirv.exec("mirv_streams " + line);
    }

    function removeStreams() {
        while (streams.length) ms("remove " + streams.pop());
    }

    async function finish(error, replaced) {
        if (stopped) return;
        stopped = true;
        delete globalThis[key];
        for (const event of listeners) event.off(key);
        if (["starting", "recording", "stopping"].includes(phase)) ms("record end");
        removeStreams();
        while (settings.length) ms("settings remove " + settings.pop());
        if (error) mirv.warning("[retrolyze] " + String(error) + "\n");
        if (!ws) return;
        if (!replaced && !disconnected) {
            send(error ? { type: "error", job, message: String(error) } : { type: "done" });
        }
        try { await output; } catch (_) {}
        try { await ws.out.close(); } catch (_) {}
        try { await input; } catch (_) {}
        try { ws.in.drop(); } catch (_) {}
        try { ws.out.drop(); } catch (_) {}
        if (opened && plan.quit && !replaced && !globalThis[key] && requestedDemo()) mirv.exec("quit");
    }

    function fail(error) {
        finish(error || "Recorder stopped", false);
    }

    function connectionLost(error) {
        disconnected = true;
        if (!stopped) fail(error || "Local processor disconnected");
    }
    globalThis[key] = () => finish(null, true);

    // These names are local to this dedicated recording session. HLAE
    // resolves the executable via ffmpeg/ffmpeg.ini or ffmpeg/bin/ffmpeg.exe.
    function preset(name, transform) {
        const options = name === "fsRgb" ? " -level 3 -slices 4 -threads 4" : " -threads 1";
        const command = "{QUOTE}{FFMPEG_PATH}{QUOTE} -nostdin -hide_banner -loglevel error -n " +
            "-f rawvideo -pixel_format {PIXEL_FORMAT} -video_size {WIDTH}x{HEIGHT} " +
            "-framerate {FRAMERATE} -i pipe:0 -an -filter_threads 1 " + transform +
            " -c:v ffv1" + options + " -f matroska {QUOTE}{AFX_OUTPUT_FILE}{QUOTE}";
        ms('settings add ffmpegEx ' + name + ' "' + command + '"');
        ms('settings edit ' + name + ' path "{STREAM_PATH}\\video.mkv"');
        settings.push(name);
    }

    function add(preset, name, setting) {
        ms("add " + preset + " " + name);
        streams.push(name);
        ms("edit " + name + " settings " + setting);
    }

    function matte(name) {
        add("playersMatte", name, "fsAlpha");
        // Keep depth from everyone and from the scene. Only objects explicitly
        // matched by an actionFilter draw colour/alpha in this pass.
        ms("edit " + name + " playersAction zOnly");
        ms("edit " + name + " firstPersonLegsAction zOnly");
    }

    function configure() {
        if (!settings.length) {
            preset("fsRgb", "-pix_fmt bgr0");
            preset("fsAlpha", "-vf alphaextract -pix_fmt gray");
            preset("fsLight", "-vf scale=out_range=full,format=gray -pix_fmt gray");
            ms("record startMovieWav 0");
            ms("record screen enabled 0");
            ms("record fps " + plan.fps);
            ms("record take take");
        }
        ms('record name "' + clip.output + '"');
        add("normal", "rgb", "fsRgb");
        ms("edit rgb capture beforeUi");
        handles.forEach((handle, i) => {
            const name = "body" + i;
            matte(name);
            if (handle !== null) ms('edit ' + name + ' actionFilter addEx "handle=' + handle + '" action=draw');
        });
        // One shared head-material pass. Intersect it with each body's alpha
        // downstream. A material is a proxy, not an anatomical segmentation.
        matte("head");
        for (const material of ["head", "balaclava", "lenses", "eyeball", "helmet", "visor",
            "hair", "glasses", "_hat", "shemagh", "front_breather", "gendarmerie_gasmask",
            "tm_professional_mask"]) {
            ms('edit head actionFilter addEx "name=\\*characters/models/\\*' + material + '\\*" action=draw');
        }
        add("viewModelMatte", "viewmodel", "fsAlpha");
        add("particlesBlack", "particlesblack", "fsLight");
        add("particlesWhite", "particleswhite", "fsLight");
    }

    // Do not retain entity wrappers between callbacks. Controller slots can
    // be reused, so check both Steam ID and the full pawn handle every frame.
    function discover() {
        slots = new Map();
        for (let i = 1; i <= 64; ++i) {
            const c = mirv.getEntityFromIndex(i);
            if (c && c.isPlayerController()) slots.set(String(c.getSteamId()), i);
        }
    }

    function entity(handle) {
        return mirv.isHandleValid(handle) ? mirv.getEntityFromIndex(mirv.getHandleEntryIndex(handle)) : null;
    }

    function player(id) {
        const slot = slots.get(id);
        if (!slot) return null;
        const c = mirv.getEntityFromIndex(slot);
        if (!c || !c.isPlayerController() || String(c.getSteamId()) !== id) return null;
        const handle = c.getPlayerPawnHandle();
        const pawn = entity(handle);
        if (!pawn || !pawn.isPlayerPawn() || pawn.getHealth() <= 0 ||
            mirv.getHandleEntryIndex(pawn.getPlayerControllerHandle()) !== slot) return null;
        const team = pawn.getTeam();
        return team === 2 || team === 3 ? { slot, team, handle, pawn } : null;
    }

    function observerPawn() {
        const local = mirv.getEntityFromSplitScreenPlayer(0);
        return local && entity(local.getPlayerPawnHandle());
    }

    function watching(pov, observer) {
        return !!(pov && observer && observer.getObserverMode() === 2 &&
            observer.getObserverTargetHandle() === pov.handle);
    }

    function subject(id, index, pov) {
        const p = player(id);
        if (!p || p.team === pov.team || p.handle !== handles[index]) return null;
        const origin = p.pawn.getOrigin(), eye = p.pawn.getRenderEyeOrigin();
        if (!origin.every(Number.isFinite) || !eye.every(Number.isFinite)) return null;
        const attachments = {};
        for (const name of ["eyes", "head", "chest", "weapon_hand_l", "weapon_hand_r", "foot_l", "foot_r"]) {
            const a = p.pawn.getAttachment(name);
            if (!a) continue;
            const pos = [a.position.x, a.position.y, a.position.z];
            if (pos.every(Number.isFinite) && pos.some(v => v !== 0) &&
                pos.every((v, i) => Math.abs(v - origin[i]) < 192)) attachments[name] = pos;
        }
        return { eye, origin, attachments, alive: true, handle: p.handle };
    }

    function seek() {
        clip = plan.jobs[job];
        if (++attempts > 3) throw new Error("Cannot seek and lock first-person POV for clip " + job);
        phase = "seeking";
        waits = 0;
        seekTick = Math.max(0, clip.start - 128 * attempts);
        mirv.exec("demo_timescale 1");
        mirv.exec("demo_gototick " + seekTick);
        mirv.exec("demo_resume");
        mirv.exec("spec_show_xray 0");
    }

    function prepare(tick) {
        if (++waits > 3000) return seek();
        if (mirv.isDemoPaused() && waits % 8 === 0) mirv.exec("demo_resume");
        if (phase === "seeking") {
            // Ignore frames still belonging to the previous camera/round.
            if (tick < seekTick - 3 || tick > Math.max(seekTick + 64, clip.start - 12)) {
                if (waits >= 120) seek();
                return;
            }
            phase = "locking";
            waits = 0;
        }
        if (tick >= clip.start + 1) return seek();
        if (waits % 8 === 0) discover();
        const pov = player(clip.pov);
        if (!pov) return;
        const observer = observerPawn();
        if (!watching(pov, observer)) {
            if (waits % 4 === 0) {
                mirv.exec("spec_player " + pov.slot);
                if (observer && observer.getObserverMode() !== 2) mirv.exec("spec_mode 2");
            }
            return;
        }
        if (tick < clip.start - 16 || mirv.isDemoPaused()) return;
        discover();
        povHandle = pov.handle;
        handles = clip.enemies.map(id => {
            const other = player(id);
            return other && other.team !== pov.team ? other.handle : null;
        });
        configure();
        phase = "starting";
        waits = 0;
        ms("record start");
    }

    function started(e) {
        requirePlan(phase === "starting" && requestedDemo() && e.takeFolder, "Unexpected record start");
        phase = "recording";
        count = usable = stalled = 0;
        previousTick = -Infinity;
        send({ type: "start", job, takeFolder: e.takeFolder, streams: streams.slice() });
    }

    function ended() {
        requirePlan(phase === "stopping", "Recording ended before the clip boundary");
        // HLAE dispatches recordEnd before it finishes closing its streams.
        // The next engine job-queue pass can run even if a paused or finished
        // replay no longer produces a new camera view.
        phase = "flushing";
        Promise.resolve().then(flush).catch(fail);
    }

    function flush() {
        if (stopped || phase !== "flushing") return;
        removeStreams();
        requirePlan(usable > 0, "No frames in the requested POV and tick interval");
        phase = "waiting";
        send({ type: "end", job, frames: count, validFrames: usable });
    }

    function view(e) {
        if (phase === "opening" || phase === "waiting") return;
        if (phase === "flushing") return flush();
        if (!requestedDemo()) {
            if ((phase === "loading" || phase === "seeking") && ++waits < 3000) return;
            throw new Error("The requested demo is not playing");
        }
        if (phase === "loading") return seek();
        const demoTick = mirv.getDemoTick(), tick = mirv.getDemoTime() * 64;
        requirePlan(Number.isFinite(tick) && Number.isInteger(demoTick), "Demo clock unavailable");
        if (phase === "seeking" || phase === "locking") return prepare(tick);
        if (phase === "starting") {
            requirePlan(++waits < 120, "HLAE did not start recording. Check output path and FFmpeg settings");
            return;
        }
        // Send one entry per rendered view, including pre-roll and any frame
        // between the stop request and the actual end callback. Never shift
        // later labels into a dropped frame's place.
        const pov = player(clip.pov), v = e.currentView;
        const valid = tick >= clip.start && tick < clip.end && tick > previousTick &&
            watching(pov, observerPawn()) && pov.handle === povHandle;
        const subjects = clip.enemies.map((id, i) => valid ? subject(id, i, pov) : null);
        if (valid) ++usable;
        stalled = tick === previousTick ? stalled + 1 : 0;
        send({ type: "frame", job, index: count++, tick, demoTick, fraction: tick - demoTick, valid, subjects,
            eye: [v.x, v.y, v.z], angles: [v.rX, v.rY, v.rZ], fov: v.fov, width: e.width, height: e.height });
        previousTick = tick;
        // A demo can pause at EOF just short of its exclusive end tick.
        // Otherwise preserve the normal trailing frame and recorded order.
        const atPausedEnd = mirv.isDemoPaused() && tick + 64 / plan.fps >= clip.end;
        if (phase === "recording" && (tick >= clip.end || atPausedEnd)) {
            phase = "stopping";
            waits = 0;
            ms("record end");
            mirv.exec("demo_pause");
        } else if (phase === "stopping") {
            requirePlan(++waits < 120, "HLAE did not stop recording");
        } else if (stalled > 0) {
            requirePlan(stalled < 64, "Demo clock stalled before the clip boundary");
            if (stalled % 8 === 0 && mirv.isDemoPaused()) mirv.exec("demo_resume");
        }
        requirePlan(count < (clip.end - clip.start + 64) * plan.fps / 32 + 128, "Demo clock stalled");
    }

    async function receive() {
        for (;;) {
            let message;
            try { message = await ws.in.next(); }
            catch (error) { connectionLost(error); return; }
            if (message === null) {
                connectionLost();
                return;
            }
            if (stopped) continue;
            requirePlan(message === "next" && phase === "waiting", "Unexpected processor response");
            if (++job === plan.jobs.length) {
                finish(null, false);
            } else {
                // A take may take time to decode. Drive the next
                // seek from its acknowledgement, not a future paused view.
                requirePlan(requestedDemo(), "The selected demo stopped between clips");
                attempts = 0;
                seek();
            }
        }
    }

    async function run() {
        requirePlan(/^ws:\/\/127\.0\.0\.1:\d{1,5}\/[a-zA-Z0-9_-]+$/.test(plan.url),
            "Expected a tokenized loopback WebSocket");
        ws = await mirv.connect_async(plan.url);
        if (stopped) {
            await ws.out.close();
            await ws.in.next();
            ws.in.drop();
            ws.out.drop();
            return;
        }
        input = receive();
        input.catch(fail);
        checkPlan();
        listen(mirv.events.recordStart, started);
        listen(mirv.events.recordEnd, ended);
        listen(mirv.events.cViewRenderSetupView, view);
        phase = "loading";
        mirv.exec('playdemo "' + plan.demo + '"');
        opened = true;
    }
    run().catch(fail);
})(globalThis.RETROLYZE);
