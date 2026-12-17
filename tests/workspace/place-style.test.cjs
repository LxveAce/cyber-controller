"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { readFileSync, readdirSync } = require("node:fs");
const { join } = require("node:path");
const maps = join(__dirname, "../../src/ui/web/static/maps");
const source = readFileSync(join(maps, "streets.json"), "utf8").replace(/\r\n/g, "\n");
const style = JSON.parse(source);

// protomaps/basemaps-assets at 028c18f713baecad011301ff7a69acc39bcc2ae7, fonts/Noto Sans Regular
const glyphs = {
    "0-255": "62c6d49b15fa836eb6aa45e259c7ca6762f44b011b09e47776efbe4a6db1b397",
    "256-511": "2eca7561f9f566bcacfda5dd04fb5880baec1328ec0f5484678289a13994de8a",
    "512-767": "6abc80badad0e823e228ab739515be257c8b33bc68bb077dd873030e9b2d143a",
    "768-1023": "537ccbee79180f4f8b3f6d2bdd27df979260ce1a0358c40d7aa7db505d9b03aa",
    "7680-7935": "b9100ec886dff647198802c41d1ca6df9e6f82325179d8d71e3d377b5fe8682e",
    "8192-8447": "8ea977a587352fe31b4159ffdbc9a40be79056f2472017c742ea1e4a931864b9",
};
const sha = data => createHash("sha256").update(data).digest("hex");

test("MapLibre accepts the compact street style and rejects a broken layer", async () => {
    assert.equal(Buffer.byteLength(source), 1204);
    assert.equal(source, JSON.stringify(style) + "\n");
    global.self = global;
    const libre = await import("../../src/ui/web/static/maps/libre/maplibre-gl.mjs");
    assert.equal(libre.getVersion(), "6.22.0");
    // Stop after the real validator, before creating sources or requesting GPU resources.
    const accepted = new Error("validated");
    const target = {
        fire(event) { throw event.error; },
        setGlobalState() { throw accepted; },
    };
    const load = spec => libre.Style.prototype._load.call(target, spec, {validate: true});
    assert.throws(() => load(style), error => error === accepted);
    assert.throws(() => load({...style, layers: [{id: "bad", type: "fill"}]}),
        /missing required property "source"/);
});

test("only the selected vector pack and the local font supply map content", () => {
    assert.deepEqual(Object.keys(style).sort(), ["glyphs", "layers", "name", "sources", "version"]);
    assert.deepEqual(style.sources, {pack: {type: "vector", tiles: ["ccpack://selected/{z}/{x}/{y}"]}});
    assert.equal(style.glyphs, "/static/maps/fonts/{fontstack}/{range}.pbf");
    assert.doesNotMatch(source, /https?:|sprite|\.pmtiles|\.mbtiles/i);
    assert.deepEqual(style.layers.map(l => l["source-layer"]),
        [undefined, "water", "buildings", "roads", "roads", "places"]);
    for (const layer of style.layers.filter(l => l.type === "symbol")) {
        assert.deepEqual(layer.layout["text-font"], ["noto-sans-regular"]);
        // The vector reader withholds unsupported names. No other field can supply a label.
        assert.deepEqual(layer.layout["text-field"], ["get", "name"]);
    }
});

test("the local Latin ranges and the full font license match the pinned files", () => {
    const fonts = join(maps, "fonts");
    const license = readFileSync(join(fonts, "OFL.txt"), "utf8").replace(/\r\n/g, "\n");
    assert.equal(sha(license), "7713cfc8e3c36d5ec4aa3d6cffe7500a1b3310f8a86d914b8ea09c2a9dee7c2d");
    assert.match(license, /SIL OPEN FONT LICENSE Version 1.1/i);
    const dir = join(fonts, "noto-sans-regular");
    assert.deepEqual(readdirSync(dir).sort(), Object.keys(glyphs).map(s => s + ".pbf").sort());
    for (const [range, digest] of Object.entries(glyphs)) {
        const data = readFileSync(join(dir, range + ".pbf"));
        assert.equal(sha(data), digest);
        assert.ok(data.subarray(0, 40).includes(range));
    }
});
