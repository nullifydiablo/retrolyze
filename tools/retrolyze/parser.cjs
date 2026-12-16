// Keep the Rust parser in its own process. The parent chooses all events,
// tick ranges and fields, and interprets the resulting JSON in C++.
"use strict";
const parser = require("./node_modules/@laihoe/demoparser2-win32-x64-msvc");
const [demo, operation, fields, ranges] = process.argv.slice(2);
const columns = fields.split(",");

if (operation === "events") {
    const map = parser.parseHeader(demo).map_name;
    const events = parser.parseEvents(demo, columns);
    // No names, chat, network addresses or unrelated event payloads.
    process.stdout.write(JSON.stringify({map, events}, [
        "map", "events", "event_name", "round", "tick", "user_steamid", "xuid",
        "blind_duration", "entityid", "x", "y", "z",
    ]));
} else if (operation === "ticks") {
    // Expand compact [start,end) ranges here to stay within command-line limits.
    const ticks = new Set();
    for (const range of ranges.split(",")) {
        const [start, end, step] = range.split(":").map(Number);
        if (![start, end, step].every(Number.isSafeInteger) || start < 0 ||
            end <= start || step < 1 || end > 0x80000000) throw Error("Invalid tick request");
        for (let t = start; t < end; t += step) ticks.add(t);
    }
    const table = parser.parseTicks(demo, columns, [...ticks].sort((a, b) => a - b), undefined, true);
    process.stdout.write(JSON.stringify(table, ["tick", "steamid", ...columns]));
} else {
    throw Error("Unknown parser operation");
}
