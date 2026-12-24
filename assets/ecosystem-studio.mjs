// SPDX-License-Identifier: AGPL-3.0-only
const REPO_COLOR = {
  "aural":       { hex: "#10b981", pill: "eco-tone-emerald" },
  "pocket":      { hex: "#f97316", pill: "eco-tone-orange" },
  "pocket-apps": { hex: "#0ea5e9", pill: "eco-tone-sky" },
  "amadeus":     { hex: "#8b5cf6", pill: "eco-tone-violet" },
  "barry":       { hex: "#f59e0b", pill: "eco-tone-amber" },
  "kiln":        { hex: "#f43f5e", pill: "eco-tone-rose" },
  "dsp-lab":     { hex: "#06b6d4", pill: "eco-tone-cyan" },
  "bus":         { hex: "#64748b", pill: "eco-tone-neutral" },
  "external":    { hex: "#94a3b8", pill: "eco-tone-neutral" }
};

    const WIRE_COLOR = {
      "audio":    { hex: "#10b981", name: "Audio / PCM / WAV" },
      "symbolic": { hex: "#8b5cf6", name: "MIDI / MPE / Score" },
      "evidence": { hex: "#f97316", name: "Evidence / SQLite / Store" },
      "preset":   { hex: "#f43f5e", name: "Synth Patches / DSP" },
      "bridge":   { hex: "#0ea5e9", name: "Loopback / IPC / DAW" }
    };

    // =========================================================================
    // 2. EIGHT COMPLETE DRILLABLE ARCHITECTURE SCHEMATICS (106 NODES, 138 EDGES)
    // =========================================================================
    const GRAPHS = {
      // -----------------------------------------------------------------------
      // LEVEL 0: MASTER ECOSYSTEM ARCHITECTURE & SIGNAL BUSES (22N, 36E)
      // -----------------------------------------------------------------------
      "ecosystem": {
        title: "Master Musical Ecosystem Signal Architecture (22 Nodes · 36 Signal Flows)",
        subtitle: "Ever-evolving, genre-agnostic tools giving music makers superpowers on a computer while staying in flow · Double-click any repository node to drill in.",
        width: 1900,
        height: 1120,
        zones: [
          { x: 30, y: 40, w: 280, h: 1040, label: "INPUTS, CONTROLLERS & LIVE HOSTS", color: "#64748b" },
          { x: 340, y: 40, w: 720, h: 430, label: "HEMISPHERE B1 · ALGEBRAIC THEORY & JAZZ DOCTRINE (MIT OR Apache-2.0)", color: "#8b5cf6" },
          { x: 1090, y: 40, w: 780, h: 430, label: "HEMISPHERE B2 · ZERO-SAMPLE SOUND DESIGN & REAL-TIME DSP", color: "#f43f5e" },
          { x: 340, y: 500, w: 1530, h: 135, label: "ZERO-COUPLING STANDARD ARTIFACT & PROTOCOL SEAM (NO CROSS-REPO CODE IMPORTS)", color: "#eab308" },
          { x: 340, y: 665, w: 1530, h: 415, label: "HEMISPHERE A · PORTABLE RECORDING EVIDENCE, PROVENANCE & LOOPBACK STUDIO APPS", color: "#10b981" }
        ],
        nodes: [
          // Zone 1: External Sources & Hosts
          { id: "ext-audio", repo: "external", x: 52, y: 105, w: 236, h: 98, title: "Local Recordings & Streams", tag: ".wav · .flac · f32le stdin", lines: ["Complete-file SHA-256 byte identity", "Live PCM capture & archival stems"], detail: "Raw recorded audio enters AURAL and Pocket strictly by complete-file SHA-256 byte identity — never by song title or streaming URI.", cmd: "pocket identify ./recording.wav" },
          { id: "ext-scores", repo: "external", x: 52, y: 265, w: 236, h: 98, title: "Scores, MIDI & Jazz Charts", tag: ".mid · .musicxml · **kern · irealb://", lines: ["Classical corpora & Humdrum **kern", "BYO iReal Pro & Impro-Visor .ls"], detail: "Standard notation, MIDI files, and user-supplied lead-sheet charts flow cleanly into Amadeus, Barry, and AURAL scores.", cmd: "amadeus analyze-file ./piece.musicxml" },
          { id: "ext-midi-hw", repo: "external", x: 52, y: 518, w: 236, h: 98, title: "WebMIDI & MPE Controllers", tag: "Notes · PitchBend · CC74 · Pressure", lines: ["Live Trading-4s player input", "Expressive MPE & MPC pad triggers"], detail: "Physical MIDI keyboards, MPE surfaces, and pad controllers drive Barry Trading-4s, Amadeus/Barry CLAP plugins, and DSP-Lab.", cmd: "node adapters/typescript/web-demo/serve.mjs" },
          { id: "ext-daw-dj", repo: "external", x: 52, y: 815, w: 236, h: 110, title: "Ableton Live 12 & Serato/FLX4", tag: ".als · Max for Live · DDJ-FLX4", lines: ["Saved .als projects & open sessions", "Serato 5.0 Extended + hardware MIDI"], detail: "Pocket observes open Live 12 sessions read-only via Baste.amxd, parses/promotes .als sets via Thread/Stitch/Pipette, and supervises Serato/FLX4 via Shuttle.", cmd: "pocket baste" },

          // Zone 2: Amadeus & Barry
          { id: "amadeus-core-node", repo: "amadeus", drill: "amadeus", x: 368, y: 90, w: 315, h: 150, title: "amadeus v1.0 · Theory, Corpus & MCP", tag: "13 Crates · 10 MCP · 32-Work Corpus", lines: ["SL₂(ℤ) Pitch · 224 Forte · Florid Fux · Chew 3D Spiral", "VoSA · GTTM reduction · 5..128-EDO Wilson MOS/CPS", "amadeus-mcp (10 tools) · amadeus-ml WAV · 32-work corpus"], detail: "Doctrine-neutral general music theory single source of truth (#![forbid(unsafe_code)]) supporting Classical & Jazz dialects and 5-Limit JI / 19 & 31-EDO / Scala tunings.", cmd: "amadeus voice-lead \"Dm9 G13 Cmaj9\" --style drop2" },
          { id: "amadeus-targets-node", repo: "amadeus", drill: "amadeus", x: 368, y: 288, w: 315, h: 148, title: "amadeus · 6-Bus Worklet & GUI Plug", tag: "MIDI 2.0 .midi2 · ABC/MEI · MTS-ESP", lines: ["MIDI 2.0 UMP, MPE, MusicXML 4, ABC 2.1, MEI 5 & JamWire", "49.8 KB 6-bus 32-voice WASM AudioWorklet v2 + VU meters", "60fps Editor GUI CLAP/VST3 + live dlopen MTS-ESP Master"], detail: "Compiles Amadeus’s pure-Rust theory and microtonal tuning engines to native CLAP/VST3 DAW plugins, zero-COOP/COEP browser AudioWorklets, Python abi3, and CLI.", cmd: "amadeus play-prog \"Fmaj7 E7alt Am9\" --groove bossa" },

          { id: "barry-core-node", repo: "barry", drill: "barry", x: 720, y: 90, w: 315, h: 150, title: "barry v1.0 · Q₄, Monograph & Sidecar", tag: "7 Crates · 37 Modules · 10 MCP Tools", lines: ["48-vertex Q₄ · Monk Bipolar X-Ray · 6 Scales of Chords", "barry-mcp (10 tools) & <32KB hard-masked barry-ml sidecar", "32-work 4-Century Theory of Theories Monograph + fuzz"], detail: "Formally proved computational realization of Barry Harris’s harmonic and melodic system, expanded via ADR-006 as a Rosetta Lens across modern jazz.", cmd: "barry lattice G7" },
          { id: "barry-targets-node", repo: "barry", drill: "barry", x: 720, y: 288, w: 315, h: 148, title: "barry · 12 PWA Studios, Jam & Tauri", tag: "WebRTC Jam · CQT Mic · 60fps CLAP", lines: ["12th Studio WebRTC Jam Room · 6-Stem Mixer · CQT Mic X-Ray", "Dual-Geometry (3D Spiral ↔ 4D Q₄) · @barry-jazz/strudel", "60fps Q₄ GUI barry-plug CLAP/VST3 & <15 MB Tauri v2"], detail: "Delivers Barry as a live practice companion ('iReal Pro with a Brain') across 8 browser studios, @strudel/core live coding, 10-channel Web MIDI, and DAW MIDI-FX.", cmd: "barry compare --benchmark giant-steps" },

          // Zone 3: Kiln & DSP-Lab
          { id: "kiln-engines-node", repo: "kiln", drill: "kiln", x: 1118, y: 90, w: 345, h: 150, title: "kiln v0.5 · 11 Physical Synth Engines", tag: "MIT Python + Rust · 0 Samples", lines: ["foley · hand_drums v3 · rhodes · vocal · techno_kick", "plucked & bowed strings · brass_swell · metallophone", "microsound_field · acoustic_drums + 5-stem mix critic"], detail: "Synthesizes expressive physical, electro-mechanical, vocal-formant, and club sub instruments from first principles without a single recorded sample library.", cmd: "kiln render all --out ./renders --room" },
          { id: "kiln-eval-node", repo: "kiln", drill: "kiln", x: 1118, y: 288, w: 345, h: 148, title: "kiln · CMA-ES, CLAP/VST3, SFZ & MCP", tag: "KilnSynth.clap · <3ms Worklet · 11 MCP", lines: ["Native Rust KilnSynth.clap/.vst3 + <3ms AudioWorklet", "CMA-ES target-WAV match & Vital↔Serum2 translator", "kiln bake (.sfz v2) · kiln serve Studio · kiln-mcp (11)"], detail: "Closes the sound-design loop by pairing quantitative acoustic self-critique (attack ms, 5-band dB, mono corr, Multi-Res STFT) with human ear-audit rooms.", cmd: "kiln export-vital sighing_vocal_pad --out ./vocal.vital" },

          { id: "dsplab-core-node", repo: "dsp-lab", drill: "dsp-lab", x: 1500, y: 90, w: 345, h: 150, title: "dsp-lab · Twin C++20/Rust (Waves 1–7)", tag: "<1e-7 Parity · 8×8 FDN · Dual-Clock E9", lines: ["Ch-MPE PolySynth · 16-zone SampleZoneEngine + chokes", "2-in/2-out Chorus/Phaser/Limiter + 8×8 Householder FDN", "Kaiser 28-bit Sinc, PhaseVocoder & BS.1770-4 AURAL"], detail: "Maintains bit-identical synthesis & nonlinear analog modeling across zero-dependency C++20 ([[clang::nonblocking]] RTSan) and Rust (rt_no_alloc) cores.", cmd: "(cd rust && cargo test)" },
          { id: "dsplab-targets-node", repo: "dsp-lab", drill: "dsp-lab", x: 1500, y: 288, w: 345, h: 148, title: "dsp-lab · Gates E3–E9, cpal & Clasp", tag: "CoreAudio · cpal · JUCE 8 · Clasp Bench", lines: ["Glass-box Pocket Gates E3–E7 + Gate E9 XRUN/takeover", "CoreAudio + Rust cpal + JUCE 8 + dsplab_reference/v1", "SAB Atomics Worklet + Clasp Voicing/Pad Workbench"], detail: "Delivers DSP-Lab’s real-time MPE engine to DAW plugins, standalone native audio, offline Python automation tests, and cross-origin-isolated WebAudio.", cmd: "python3 adapters/python/tests/test_dsp_quality.py" },

          // Zone 4: Central Open Artifact & Protocol Seam (4 Explicit Bus Nodes)
          { id: "bus-midi", repo: "bus", x: 368, y: 536, w: 335, h: 78, title: "MIDI, Microtonal MPE & 10-Ch Bus", tag: "SMF1 .mid · MPE ±0.35c · WebMIDI", lines: ["Standard & per-note MPE pitch-bend streams", "Zero-code bridge across Rust, DAWs & Pocket"], detail: "Connects Amadeus/Barry symbolic solvers and CLAP MIDI-FX directly to DSP-Lab MPE voices, Vital/Serum patches, and Pocket material_import.", cmd: "pocket material-import --spec @midi.json" },
          { id: "bus-score", repo: "bus", x: 740, y: 536, w: 335, h: 78, title: "Notation & Chart Interchange Bus", tag: "MusicXML 4.0 · **kern · .abc · irealb://", lines: ["Lossless hierarchical & rational notation", "Shared by Amadeus, Barry & AURAL Scores"], detail: "Allows polyphonic scores and harmonic charts to round-trip between Amadeus/Barry and AURAL’s pocket.aural-score/v1 layer.", cmd: "pocket aural-score-export --spec @export.json" },
          { id: "bus-preset", repo: "bus", x: 1112, y: 536, w: 335, h: 78, title: "Open Synth Preset & PatchSpec Bus", tag: ".vital JSON · dsplab.preset/v1", lines: ["Plain-text versionable synthesizer patches", "Cataloged by SHA-256 in Pocket instruments"], detail: "Kiln emits playable .vital 1.5.5 JSON and Serum 2 dicts; DSP-Lab shares flat dsplab.preset/v1 JSON across C++, Rust, Python, and WASM.", cmd: "kiln list --json" },
          { id: "bus-wav", repo: "bus", x: 1484, y: 536, w: 360, h: 78, title: "Immutable PCM / WAV Byte Bus", tag: "24-bit / float64 WAV · SHA-256", lines: ["Deterministic renders & untouched recordings", "Pinned by complete-file SHA-256 hash"], detail: "The universal audio handoff seam: Kiln, DSP-Lab, Amadeus, and studio recordings enter AURAL and Pocket as immutable byte-hashed WAV/FLAC files.", cmd: "pocket identify ./render.wav" },

          // Zone 5: Hemisphere A (AURAL -> Pocket -> Clasp -> Pocket-Apps)
          { id: "aural-store-node", repo: "aural", drill: "aural", x: 368, y: 710, w: 335, h: 152, title: "AURAL · Portable SQLite Store (L1)", tag: "pocket.aural/v1 · 5 SQLite Tables", lines: ["Pinned to source.sha256 & [start_frame, end_frame)", "meta · layers · coverage · documents · records", "4 basis kinds: measurement | hypothesis | authored | listener"], detail: "Single-file portable SQLite evidence store where uncovered spans are never mistaken for silence and edits always create immutable child editions.", cmd: "pocket aural-inspect --spec '{\"aural_path\":\"track.aural\"}'" },
          { id: "aural-providers-node", repo: "aural", drill: "aural", x: 368, y: 898, w: 335, h: 152, title: "AURAL · 40+ Analysis & Score Tools", tag: "5-Band v2 · Zoom-Out · Drift & Flams", lines: ["BS.1770-4 LUFS · 5-band FFT · low-end dropouts", "Multi-scale tonal & cue downbeat/phrase zoom-out", "Phase-histogram BPM, drift warps & overlap flams"], detail: "40+ read/enrich providers powering single-pass dj_prep, multi-scale tonal & downbeat zoom-out, drift-tracked warps, overlap flam checks, edition diffs, and polyphonic scores.", cmd: "pocket aural-build --spec '{\"audio_path\":\"in.wav\",\"output_path\":\"out.aural\"}'" },

          { id: "pocket-core-node", repo: "pocket", drill: "pocket", x: 750, y: 710, w: 355, h: 152, title: "pocket · Core, Chalk, MIDI & Stems", tag: "Layer 2 · 176 Strict Caps / 236 MCP", lines: ["Chalk multi-stem VQT/ONNX transcription & score reconcile", "Harmony (winner_selected: false) · deterministic Rhodes WAV", "16-pad choke/revision zones · Butterworth/SAM stems"], detail: "One Python implementation exposed identically via Python, pocket CLI, pocket-mcp (236 tools), and pocket clasp over content-addressed store_root journals.", cmd: "pocket capabilities-list --spec '{}'" },
          { id: "pocket-live-node", repo: "pocket", drill: "pocket", x: 750, y: 898, w: 355, h: 152, title: "pocket · Live 12, Gates & Crates", tag: "ALS Integrity · 5-Axis Audit · Crates", lines: ["Baste.amxd + Thread + 4-gate validate_als_integrity", "Portal warps, set_render_audit & verify_render_delivery", "audit_crate_candidates → Weave/Whisker & hardlink sets"], detail: "Bridges immutable evidence to studio & crate workflows with 4-gate Live 12 .als checks, portal warps, multi-slice & 5-axis render audits, and crate hygiene.", cmd: "pocket validate-als-integrity --spec '{\"path\":\"./set.als\"}'" },

          { id: "clasp-node", repo: "pocket-apps", drill: "pocket-apps", x: 1152, y: 785, w: 310, h: 185, title: "Clasp · Loopback Gateway (Shipped)", tag: "127.0.0.1 · pocket.clasp/v1 (#35)", lines: ["Draft 2020-12 strict JSON input validation", "Per-process X-Pocket-CSRF + strict CSP", "Workspace path guards & HTTP 206 streaming", "Auto-serves /clasp/v1/client.mjs + audit log"], detail: "Clean HTTP/JSON security & schema boundary decoupling MIT browser micro-apps from AGPL pocket_music Python internals.", cmd: "pocket clasp --workspace ./music --apps-dir ./pocket-apps/apps" },
          { id: "pocket-apps-node", repo: "pocket-apps", drill: "pocket-apps", x: 1505, y: 710, w: 340, h: 340, title: "pocket-apps · 8 v2 Workbenches (L4)", tag: "MIT · Multi-Lane · Synced A/B · Audits", lines: ["1. aural-lens v2 · 2. harmony-bench · 3. jazz-ear", "4. stem-bench v2 — Synced A/B deck, FFT & pre-roll warp", "5. pad-kit v2 — 16 choke pads, swing/triplet & revisions", "6. set-audit v0.2 — 5-axis post-render & seam triage", "7. explorer (176 caps) · 8. audio-check starter"], detail: "Eight zero-CDN, zero-bundler local workbenches styled with pocket-ui.css archival paper/terracotta tokens and 4 color-coded evidence pills.", cmd: "pocket clasp --workspace ./music --app-dir aural-lens=./pocket-apps/apps/aural-lens" }
        ],
        edges: [
          // External inputs
          { from: "ext-scores", to: "amadeus-core-node", kind: "symbolic", label: ".mid / MusicXML / **kern" },
          { from: "ext-scores", to: "barry-core-node", kind: "symbolic", label: "irealb:// & .ls charts" },
          { from: "ext-midi-hw", to: "barry-targets-node", kind: "symbolic", label: "WebMIDI Trading-4s" },
          { from: "ext-midi-hw", to: "dsplab-targets-node", kind: "symbolic", label: "Live MPE / CC74" },
          { from: "ext-audio", to: "bus-wav", kind: "audio", label: "Raw WAV / FLAC bytes" },
          { from: "ext-audio", to: "aural-store-node", kind: "audio", label: "SHA-256 + f32le stream" },
          { from: "ext-daw-dj", to: "pocket-live-node", kind: "bridge", label: ".als / Baste.amxd / FLX4" },

          // Amadeus <-> Barry
          { from: "amadeus-core-node", to: "barry-core-node", kind: "symbolic", label: "1-way Rust crate dep" },
          { from: "amadeus-core-node", to: "amadeus-targets-node", kind: "symbolic", label: "Score IR & JI/EDO Hz" },
          { from: "barry-core-node", to: "barry-targets-node", kind: "symbolic", label: "Q₄ voicings & PCFG lines" },
          { from: "amadeus-core-node", to: "barry-targets-node", kind: "symbolic", label: "Dual-Lens baseline" },

          // Hemisphere B -> Central Seam Buses
          { from: "amadeus-targets-node", to: "bus-midi", kind: "symbolic", label: "SMF1 & MPE ±0.35c" },
          { from: "amadeus-targets-node", to: "bus-score", kind: "symbolic", label: "MusicXML / **kern / .ly" },
          { from: "amadeus-targets-node", to: "bus-wav", kind: "audio", label: "7-patch FM WAV" },
          { from: "barry-targets-node", to: "bus-midi", kind: "symbolic", label: "10-Ch Web MIDI & CLAP" },
          { from: "barry-targets-node", to: "bus-score", kind: "symbolic", label: "Harmonized charts" },
          { from: "kiln-engines-node", to: "kiln-eval-node", kind: "audio", label: "48kHz physical stems" },
          { from: "kiln-eval-node", to: "bus-preset", kind: "preset", label: ".vital 1.5.5 JSON" },
          { from: "kiln-eval-node", to: "bus-wav", kind: "audio", label: "24-bit WAV + manifest" },
          { from: "dsplab-core-node", to: "dsplab-targets-node", kind: "audio", label: "C-ABI / SIMD / WASM" },
          { from: "dsplab-targets-node", to: "bus-preset", kind: "preset", label: "dsplab.preset/v1" },
          { from: "dsplab-targets-node", to: "bus-wav", kind: "audio", label: "Parity-verified WAV" },

          // Cross-Hemisphere B synthesis driving
          { from: "bus-midi", to: "dsplab-targets-node", kind: "symbolic", label: "MPE pitch/timbre/press" },
          { from: "bus-midi", to: "kiln-eval-node", kind: "symbolic", label: "Headless Serum2 MIDI" },

          // Central Seam Buses -> Hemisphere A
          { from: "bus-wav", to: "aural-store-node", kind: "audio", label: "identify_audio SHA-256" },
          { from: "bus-wav", to: "pocket-core-node", kind: "audio", label: "Source frames & stems" },
          { from: "bus-midi", to: "pocket-core-node", kind: "symbolic", label: "material_import SMF" },
          { from: "bus-score", to: "aural-providers-node", kind: "symbolic", label: "aural_score_attach" },
          { from: "bus-preset", to: "pocket-core-node", kind: "preset", label: "preset_catalog SHA-256" },

          // Inside Hemisphere A: AURAL <-> Pocket <-> Clasp <-> Pocket-Apps
          { from: "aural-store-node", to: "aural-providers-node", kind: "evidence", label: "Indexed frame queries" },
          { from: "aural-providers-node", to: "pocket-core-node", kind: "evidence", label: "aural_to_material" },
          { from: "aural-providers-node", to: "pocket-live-node", kind: "evidence", label: "create_aural_record_bag" },
          { from: "pocket-core-node", to: "pocket-live-node", kind: "evidence", label: "Playable kits & warps" },
          { from: "pocket-live-node", to: "ext-daw-dj", kind: "bridge", label: "Promoted .als & moves" },
          { from: "pocket-core-node", to: "clasp-node", kind: "bridge", label: "Draft 2020-12 providers" },
          { from: "clasp-node", to: "pocket-apps-node", kind: "bridge", label: "/clasp/v1/client.mjs + 206" }
        ],
        journeys: [
          { id: "all", name: "All Ecosystem Signal Flows (36 Wires)", nodes: [], edges: [] },
          { id: "j-kiln-padkit", name: "Journey 1 · Kiln Zero-Sample Synth → AURAL → Pad-Kit Drum Rack", nodes: ["kiln-engines-node", "kiln-eval-node", "bus-wav", "aural-store-node", "aural-providers-node", "pocket-core-node", "clasp-node", "pocket-apps-node"], edges: [16, 18, 24, 29, 30, 34, 35] },
          { id: "j-jazz-bench", name: "Journey 2 · Amadeus/Barry Q₄ Jazz ↔ Pocket Harmony-Bench Human A/B", nodes: ["ext-scores", "amadeus-core-node", "barry-core-node", "barry-targets-node", "bus-midi", "pocket-core-node", "clasp-node", "pocket-apps-node"], edges: [0, 7, 9, 14, 26, 34, 35] },
          { id: "j-mpe-dsplab", name: "Journey 3 · Amadeus 5-Limit JI / 31-EDO MPE → DSP-Lab Real-Time Synth", nodes: ["amadeus-core-node", "amadeus-targets-node", "bus-midi", "dsplab-targets-node", "dsplab-core-node", "bus-wav"], edges: [8, 11, 22, 19, 21] },
          { id: "j-live-pipette", name: "Journey 4 · Ableton Live Baste/Thread → Stitch Trial → Pipette Promotion", nodes: ["ext-daw-dj", "pocket-live-node", "pocket-core-node", "aural-providers-node"], edges: [6, 32, 31, 33] }
        ]
      },

      // -----------------------------------------------------------------------
      // SUB-CHART 1: AURAL (pocket.aural/v1) INTERNAL SCHEMATIC (12N, 15E)
      // -----------------------------------------------------------------------
      "aural": {
        title: "AURAL Sub-Chart · Layer 1 Portable SQLite Recording Evidence (40+ Providers)",
        subtitle: "Internal dataflow from SHA-256 audio bytes & live f32le stdin journals through 4 separated basis layers into 5 SQLite tables and downstream bridges.",
        width: 1680,
        height: 900,
        zones: [
          { x: 30, y: 40, w: 310, h: 820, label: "1. BYTE IDENTITY & LIVE CAPTURE", color: "#10b981" },
          { x: 370, y: 40, w: 410, h: 820, label: "2. FOUR SEPARATED EVIDENCE PRODUCERS", color: "#f59e0b" },
          { x: 810, y: 40, w: 420, h: 820, label: "3. PORTABLE .AURAL SQLITE SCHEMA (5 TABLES)", color: "#0ea5e9" },
          { x: 1260, y: 40, w: 390, h: 820, label: "4. AUDITS, DIFFS & ECOSYSTEM BRIDGES", color: "#8b5cf6" }
        ],
        nodes: [
          { id: "au-ident", repo: "aural", x: 55, y: 110, w: 260, h: 115, title: "identify_audio & Profiles", tag: "SHA-256 · signal | musical | dj_prep", lines: ["Verifies complete-file SHA-256 & frames", "Single-pass decode in dj_prep mode"], detail: "Every .aural store is permanently bound to source.sha256, native sample_rate, channel count, and total integer frames.", cmd: "pocket identify ./track.wav" },
          { id: "au-live", repo: "aural", x: 55, y: 310, w: 260, h: 120, title: "aural-live-capture & seal", tag: "f32le Stdin · x.pocket.live_gap", lines: ["Streams live f32le PCM to append journal", "Logs exact dropout gaps; seals to WAV"], detail: "aural_live_read tails active captures without extrapolating across gaps; aural_live_seal binds the finished WAV into a sealed .aural edition.", cmd: "pocket aural-live-seal --spec @seal.json" },
          { id: "au-score-in", repo: "aural", x: 55, y: 520, w: 260, h: 120, title: "aural_score & passage_attach", tag: "basis: authored | listener", lines: ["Polyphonic pocket.aural-score/v1", "Timed lyrics, annotations & feedback"], detail: "Embeds multi-part notation (grand staff, transposing instruments, percussion) and attributed human listening notes pinned to [start_frame, end_frame).", cmd: "pocket aural-score-attach --spec @score.json" },

          { id: "au-meas", repo: "aural", x: 398, y: 95, w: 355, h: 155, title: "Signal Measurements", tag: "basis = 'measurement'", lines: ["signal.window v2: sub, low_mid, presence, brilliance, air", "signal.loudness: BS.1770-4 LUFS & 4x true_peak_dbtp", "rhythm.attack (kick/snare) & low_end_dropouts"], detail: "100 ms rectangular FFT windows and K-weighted loudness facts that are 100% repeatable from the source PCM bytes.", cmd: "pocket aural-query --spec '{\"aural_path\":\"t.aural\",\"layers\":[\"signal.window\"]}'" },
          { id: "au-rhythm-hyp", repo: "aural", x: 398, y: 290, w: 355, h: 155, title: "Rhythm, Folds & Groove Feel", tag: "basis = 'hypothesis' (auto_edit: false)", lines: ["Reconciled 1x / 1/2x / 2x / 4:3 pulse & phrase grids", "detect_tempo_fold_autocorr (0.75x, 1.333x, 5:8)", "aural_groove_feel (4-on-floor, triplet ratio, brightness)"], detail: "Preserves competing counting hypotheses and checks Bar-1 Beat-1 rotation parity and <=140 Hz step-0 kick lock without silent edits.", cmd: "pocket aural-tempo-summary --spec '{\"aural_path\":\"t.aural\"}'" },
          { id: "au-harm-hyp", repo: "aural", x: 398, y: 485, w: 355, h: 155, title: "Split-Register Jazz Harmony", tag: "pocket.harmony.jazz-chords/v1", lines: ["24-bin/oct Brown-Puckette CQT/VQT + tuning est.", "Bass (36.7–130.8 Hz) vs HPSS Upper (164.8–2637 Hz)", "144 extended jazz templates + slash-bass + abstention"], detail: "aural_enrich(harmony_profile='jazz_v1') prevents walking basslines from smearing upper extensions and explicitly abstains on ambiguous regions.", cmd: "pocket aural-enrich --spec '{\"aural_path\":\"in.aural\",\"output_path\":\"j.aural\",\"harmony_profile\":\"jazz_v1\"}'" },
          { id: "au-notes-hyp", repo: "aural", x: 398, y: 680, w: 355, h: 130, title: "Pitch F0 & Note Projections", tag: "pitch.f0 · pitch.note · structure.repeat", lines: ["Optional Basic Pitch ONNX note projections", "4s repeated texture & boundary candidates"], detail: "Projects isolated model note hypotheses or authored score notes into queryable frame-indexed pitch.note rows.", cmd: "pocket aural-detail --spec @detail.json" },

          { id: "au-sqlite-meta", repo: "aural", x: 840, y: 120, w: 360, h: 170, title: "SQLite Tables: meta, layers, coverage", tag: "application_id = 1096110657", lines: ["meta: source.sha256, sample_rate, parent lineage", "layers: registered names & max_span range bounds", "coverage: exact [start_frame, end_frame) unions"], detail: "Because coverage is tracked explicitly per (layer, producer), uncovered regions are never confused with musical silence.", cmd: "pocket aural-validate --spec '{\"aural_path\":\"t.aural\"}'" },
          { id: "au-sqlite-rec", repo: "aural", x: 840, y: 350, w: 360, h: 195, title: "SQLite Tables: records & documents", tag: "Indexed (layer, start_frame, id)", lines: ["CHECK(basis IN ('measurement','hypothesis','authored','listener'))", "documents: full Peek JSON, scores & stem manifests", "Immutable child editions — never mutates in place"], detail: "Millisecond range queries retrieve heterogeneous evidence across all 4 basis kinds in one portable SQLite file.", cmd: "pocket aural-query --spec @range.json" },
          { id: "au-handoff", repo: "aural", x: 840, y: 610, w: 360, h: 175, title: "Grid, Flam, Layer & Handoff Audits", tag: "handoff · grid_stability · overlap_flams", lines: ["4-band transition envelopes & <=150Hz kick-flam lag", "analyze_grid_stability (drift & outro shifts) & overlap_flams", "Independent-offset aural_layer_audit + host mid-duck dB"], detail: "Audits phrase-level grid drift, Track-A/B Beat-1/3 swaps, mid-snare collisions, and layered overdubs physically without claiming subjective mix approval.", cmd: "pocket measure-overlap-flams --spec @slots.json" },

          { id: "au-exports", repo: "aural", x: 1288, y: 130, w: 335, h: 175, title: "Edition Diffs, Pitch Shift & Scores", tag: "compare_editions · recommend_pitch_shift", lines: ["Bar-by-bar sibling edition chroma/band diffs", "Null-safe harmonic compat + integer st shift rank", "Full ensemble & part MusicXML 4.0 / MIDI export"], detail: "Compares editions, ranks naturalness-biased integer semitone transpositions, and exports authored .aural scores to standard notation.", cmd: "pocket recommend-harmonic-pitch-shift --spec @pcp.json" },
          { id: "au-portal-pocket", repo: "pocket", drill: "pocket", x: 1288, y: 375, w: 335, h: 165, title: "↗ Portal: pocket Core & Crates", tag: "aural_to_material · create_aural_record_bag", lines: ["Projects scores/time-maps into store_root", "Enriches Record Bags & Whisker groove chapters", "Snaps stem_extract_eq cuts to AURAL transients"], detail: "Click “Sub-Chart ↘” to jump directly into Pocket’s Layer 2 provider architecture.", cmd: "pocket aural-to-material --spec @bridge.json" },
          { id: "au-portal-lens", repo: "pocket-apps", drill: "pocket-apps", x: 1288, y: 605, w: 335, h: 165, title: "↗ Portal: aural-lens (pocket-apps)", tag: "Clasp /clasp/v1 · 2D Canvas UI", lines: ["Visualizes signal.window, dropouts & chords", "SHA-256 byte-matched HTML5 <audio> seek", "Interactive edition diff workbench"], detail: "Click “Sub-Chart ↘” to jump directly into the Clasp & Pocket-Apps schematic.", cmd: "pocket clasp --workspace . --app-dir aural-lens=./pocket-apps/apps/aural-lens" }
        ],
        edges: [
          { from: "au-ident", to: "au-meas", kind: "audio", label: "Decoded PCM frames" },
          { from: "au-ident", to: "au-rhythm-hyp", kind: "audio", label: "Tiled Peek crops" },
          { from: "au-ident", to: "au-harm-hyp", kind: "audio", label: "Anti-aliased CQT input" },
          { from: "au-live", to: "au-sqlite-meta", kind: "evidence", label: "Sealed SHA-256 + gaps" },
          { from: "au-score-in", to: "au-sqlite-rec", kind: "symbolic", label: "authored & listener rows" },
          { from: "au-meas", to: "au-sqlite-rec", kind: "evidence", label: "measurement rows" },
          { from: "au-meas", to: "au-sqlite-meta", kind: "evidence", label: "coverage [0, frames)" },
          { from: "au-rhythm-hyp", to: "au-sqlite-rec", kind: "evidence", label: "hypothesis grids" },
          { from: "au-harm-hyp", to: "au-sqlite-rec", kind: "evidence", label: "jazz_v1 chord spans" },
          { from: "au-notes-hyp", to: "au-sqlite-rec", kind: "evidence", label: "pitch.note rows" },
          { from: "au-sqlite-meta", to: "au-sqlite-rec", kind: "evidence", label: "Foreign-key layer bounds" },
          { from: "au-sqlite-rec", to: "au-handoff", kind: "evidence", label: "4-band & phase queries" },
          { from: "au-sqlite-rec", to: "au-exports", kind: "symbolic", label: "Edition diff & MusicXML" },
          { from: "au-sqlite-rec", to: "au-portal-pocket", kind: "evidence", label: "aural_to_material / bags" },
          { from: "au-sqlite-rec", to: "au-portal-lens", kind: "bridge", label: "Clasp aural_query JSON" }
        ],
        journeys: [
          { id: "all", name: "All AURAL Internal Flows (15 Wires)", nodes: [], edges: [] },
          { id: "au-j1", name: "Pipeline · WAV Decode → 4-Basis SQLite Seal → Pocket & AURAL Lens", nodes: ["au-ident", "au-meas", "au-harm-hyp", "au-sqlite-rec", "au-portal-pocket", "au-portal-lens"], edges: [0, 2, 5, 8, 13, 14] }
        ]
      },

      // -----------------------------------------------------------------------
      // SUB-CHART 2: POCKET (pocket_music) INTERNAL SCHEMATIC (14N, 18E)
      // -----------------------------------------------------------------------
      "pocket": {
        title: "pocket Sub-Chart · Layer 2 Composable Toolkit, Chalk, Gates & Clasp (176 Capabilities · 236 MCP Tools)",
        subtitle: "One Python implementation exposed through four doors over immutable content-addressed artifact stores, Ableton Live 12 integrity gates, and crate sessions.",
        width: 1760,
        height: 980,
        zones: [
          { x: 30, y: 40, w: 300, h: 900, label: "1. FOUR DOORS & ARTIFACT JOURNAL", color: "#f97316" },
          { x: 360, y: 40, w: 430, h: 900, label: "2. CHALK, STEMS, CONTEXT, HARMONY & MIDI", color: "#10b981" },
          { x: 820, y: 40, w: 440, h: 900, label: "3. LIVE 12 INTEGRITY GATES & CRATES", color: "#8b5cf6" },
          { x: 1290, y: 40, w: 440, h: 900, label: "4. LOOPBACK REVIEW, CLASP & OPTIONAL BRIDGES", color: "#0ea5e9" }
        ],
        nodes: [
          { id: "pk-doors", repo: "pocket", x: 52, y: 100, w: 256, h: 165, title: "Four Identical Doors", tag: "Python · CLI · MCP · Clasp", lines: ["pocket_music.* library functions", "pocket <hyphen-cmd> --spec ...", "pocket-mcp (236) & pocket clasp"], detail: "CLI, MCP, and Clasp are thin transport wrappers calling the exact same public Python library functions with opt-in pocket.error/v3 hints.", cmd: "pocket capabilities-list --spec '{}'" },
          { id: "pk-store", repo: "pocket", x: 52, y: 325, w: 256, h: 175, title: "Immutable Artifact Store", tag: "store_root/artifacts/<sha256>", lines: ["Idempotent requests/<request_id>/ journals", "Refuses overwriting existing paths", "Zero implicit fades, gain, or dither"], detail: "Every mutating provider seals content-addressed receipts with actor attribution ('human' vs 'agent') and parent revision lineage.", cmd: "pocket request-status --spec @req.json" },
          { id: "pk-aural-in", repo: "aural", drill: "aural", x: 52, y: 570, w: 256, h: 155, title: "↗ Portal: AURAL Evidence (.aural)", tag: "aural_to_material ↔ material_to_aural", lines: ["Supplies verified SHA-256 & frame grids", "Groove feel, cues & polyphonic scores"], detail: "Pocket builds directly atop Layer 1 AURAL SQLite stores.", cmd: "pocket aural-inspect --spec @aural.json" },

          { id: "pk-peek", repo: "pocket", x: 388, y: 90, w: 375, h: 145, title: "Chalk Transcription, Peek & Workers", tag: "chalk domain · peek · audio_regions · ONNX", lines: ["Chalk: VQT/ONNX multi-stem + SHA/crop aural_reconcile", "Peek <=600s attacks/grids + 2h audio_region_capture", "Isolated cancellable CPU workers (job_status/cancel)"], detail: "Dedicated chalk domain (PR #36 on main) with SHA-256-verified, crop-rebased AURAL reconciliation alongside read-only Peek and background workers (automatic_edit_authorized: false).", cmd: "pocket chalk-transcribe --spec @chalk.json" },
          { id: "pk-stems", repo: "pocket", x: 388, y: 268, w: 375, h: 150, title: "Stem Isolation & Offline DSP Adapters", tag: "stem_extract_eq · SAM Audio · libsoxr", lines: ["Zero-phase Butterworth + Mid/Side EQ carver", "Offline Meta SAM Audio subprocess + Metal preflight", "catmull_rom_cubic, libsoxr_28bit & librubberband"], detail: "Explicit, versioned, non-overwriting audio derivatives with residual reconstruction checks and Bar-1 quantized pre-roll warps.", cmd: "pocket inspect-dsp-capabilities --spec '{}'" },
          { id: "pk-context", repo: "pocket", x: 388, y: 452, w: 375, h: 150, title: "Musical Context & Explicit Clocks", tag: "musical_time · context_resolve · context_edit", lines: ["Step-tempo clocks, pickups & distinct occurrences", "Separates onset, pulse, bar_one & phrase_start", "Non-destructive slips & field-locked context_edit"], detail: "Prevents silent clock-collapsing; refuses ambiguous cues rather than guessing which repeat occurrence was meant.", cmd: "pocket musical-time --spec @clock.json" },
          { id: "pk-harm-midi", repo: "pocket", x: 388, y: 636, w: 375, h: 185, title: "Harmony, MIDI & Playable Sample Zones", tag: "winner_selected: false · Drum Rack Export", lines: ["4 deterministic voicings + epiano_rhodes_trio_v1 WAV", "Enharmonic MIDI DAGs, CC64 lifecycle & MPE plans", "Integer-frame sample zones → Live 12.4.7 playable_export"], detail: "Generates reproducible harmonic, MIDI, and sample-zone materials without claiming heuristic geometry is musical taste.", cmd: "pocket harmony-voicing-propose --spec @prog.json" },

          { id: "pk-baste-thread", repo: "pocket", x: 848, y: 90, w: 385, h: 165, title: "Baste, Thread & 4-Gate ALS Integrity", tag: "Baste.amxd · set-map/v1 · als-integrity/v1", lines: ["Baste: momentary read-only LiveAPI snapshot over loopback", "Thread: offline .als tracks/clips/warps ↔ inward source frames", "validate_als_integrity: 4 Live 12 XML/ID/Pointee/media gates"], detail: "Observes open Live 12 sessions safely via Baste, maps saved .als beats to exact source frames via Thread, and validates 4 Live 12 XML integrity gates (PR #37 on main).", cmd: "pocket validate-als-integrity --spec '{\"path\":\"./project.als\"}'" },
          { id: "pk-stitch-pipette", repo: "pocket", x: 848, y: 290, w: 385, h: 175, title: "Stitch, Pipette & Render Delivery Gate", tag: "native-trial/v2 → promotion · render-delivery/v1", lines: ["Stitch: zero-fade DOUBLE-WAV cuts & relocated Live trials", "Pipette: promotes keep-attributed trial into new project", "verify_render_delivery: peak, silence, FLAC & ffmpeg reset"], detail: "Pipette rewrites only declared collected dependency hints and verify_render_delivery audits full-stream peak ceilings, interior silence, CoreAudio tail seek, and clean mid-stream ffmpeg fallback resets.", cmd: "pocket verify-render-delivery --spec '{\"path\":\"./master.wav\"}'" },
          { id: "pk-weave-whisker", repo: "pocket", x: 848, y: 500, w: 385, h: 165, title: "Crate Hygiene, Weave, Whisker & Set Builder", tag: "crate-audit/v1 · Hardlink & ALS Reconcile", lines: ["audit_crate_candidates: SHA dupes, junk titles & duration", "Weave/Whisker + hardlink/gap/spliced set_build_als", "master_only SHA-verified & reconcile_als clip/tempo sync"], detail: "Audits crate hygiene read-only, builds hardlink-staged expressive .als sets, reconciles edited .als clip bounds & tempo curves (als_reconcile_summary), and SHA-verifies master_only bounces.", cmd: "pocket audit-crate-candidates --spec '{\"paths\":[\"./crate\"]}'" },
          { id: "pk-shuttle", repo: "pocket", x: 848, y: 700, w: 385, h: 145, title: "Shuttle (Serato DJ Pro + DDJ-FLX4)", tag: "Instant Physical MIDI Takeover Revocation", lines: ["APFS crate snapshot + OCR/48kHz virtual audio read", "Executes single revision-checked moves; FLX4 revokes"], detail: "Experimental supervised live crate bridge where touching physical FLX4 controls immediately revokes agent control.", cmd: "pocket shuttle-observe --spec @shuttle.json" },

          { id: "pk-practice-ui", repo: "pocket", x: 1318, y: 100, w: 385, h: 175, title: "Loopback UIs: practice-review & workspace", tag: "127.0.0.1 · pocket.practice-feedback/v2", lines: ["Lossless browser-pcm16-original-rate/v1 previews", "Mark heard frame intervals ([ / ]) & confirm human listening", "Shared CAS Weave/Whisker crate workspace UI"], detail: "Built-in POSIX loopback pages ensuring only a human who listened can author actor_kind: 'human' listening verdicts.", cmd: "pocket practice-review --store-root ./store" },
          { id: "pk-portal-clasp", repo: "pocket-apps", drill: "pocket-apps", x: 1318, y: 330, w: 385, h: 185, title: "↗ Portal: Clasp & 8 pocket-apps", tag: "pocket.clasp/v1 · Layer 3 & Layer 4", lines: ["Exposes strict Draft 2020-12 JSON contracts over HTTP", "Powers aural-lens, harmony-bench, jazz-ear, set-audit", "Enforces CSRF, CSP, path containment & audit log"], detail: "Click “Sub-Chart ↘” to drill into the Clasp gateway and 8 MIT studio micro-applications.", cmd: "pocket clasp --workspace ./music --apps-dir ./pocket-apps/apps" },
          { id: "pk-optional", repo: "pocket", x: 1318, y: 575, w: 385, h: 205, title: "Optional Isolated External Adapters", tag: "Acquisition · Spotify · Local CLAP 512-D", lines: ["Acquisition: single-URL yt-dlp/ffmpeg (ready: false)", "Spotify Bridge: catalog-only (model_input_allowed: false)", "Embeddings: offline SHA-pinned LAION CLAP on local <=10s audio", "Instruments/Serum: file-only non-executable catalog & plans"], detail: "Strict provenance & ToS guardrails: imported Spotify metadata never enters ML models, and weights never download implicitly.", cmd: "pocket embeddings rank --spec @query.json" }
        ],
        edges: [
          { from: "pk-doors", to: "pk-store", kind: "evidence", label: "request_id journal" },
          { from: "pk-aural-in", to: "pk-context", kind: "evidence", label: "aural_to_material" },
          { from: "pk-aural-in", to: "pk-weave-whisker", kind: "evidence", label: "create_aural_record_bag" },
          { from: "pk-doors", to: "pk-peek", kind: "bridge", label: "Dispatch read/worker" },
          { from: "pk-peek", to: "pk-store", kind: "evidence", label: "Hypotheses & regions" },
          { from: "pk-stems", to: "pk-store", kind: "audio", label: "PCM_24 stem receipts" },
          { from: "pk-context", to: "pk-harm-midi", kind: "symbolic", label: "Rational time_map" },
          { from: "pk-harm-midi", to: "pk-store", kind: "symbolic", label: "Materials & ref WAVs" },
          { from: "pk-harm-midi", to: "pk-practice-ui", kind: "audio", label: "PCM16 browser preview" },
          { from: "pk-practice-ui", to: "pk-store", kind: "evidence", label: "practice-feedback/v2" },
          { from: "pk-baste-thread", to: "pk-stitch-pipette", kind: "bridge", label: "Frame-mapped .als clips" },
          { from: "pk-stitch-pipette", to: "pk-store", kind: "evidence", label: "Sealed lineage.json" },
          { from: "pk-weave-whisker", to: "pk-shuttle", kind: "bridge", label: "Whisker lane options" },
          { from: "pk-weave-whisker", to: "pk-baste-thread", kind: "symbolic", label: "set_build_als 9 styles" },
          { from: "pk-store", to: "pk-portal-clasp", kind: "bridge", label: "Schema-checked receipts" },
          { from: "pk-stems", to: "pk-portal-clasp", kind: "audio", label: "stem-bench derivatives" },
          { from: "pk-harm-midi", to: "pk-portal-clasp", kind: "symbolic", label: "harmony-bench & pad-kit" },
          { from: "pk-optional", to: "pk-weave-whisker", kind: "evidence", label: "Catalog & 512-D vectors" }
        ],
        journeys: [
          { id: "all", name: "All Pocket Internal Flows (18 Wires)", nodes: [], edges: [] },
          { id: "pk-j1", name: "Ableton Loop · Baste/Thread → Stitch v2 Native Trial → Pipette Promotion", nodes: ["pk-doors", "pk-baste-thread", "pk-stitch-pipette", "pk-store"], edges: [0, 10, 11] },
          { id: "pk-j2", name: "Harmony Loop · Context → Voicing Candidates → Human Practice Review", nodes: ["pk-aural-in", "pk-context", "pk-harm-midi", "pk-practice-ui", "pk-store"], edges: [1, 6, 8, 9] }
        ]
      },

      // -----------------------------------------------------------------------
      // SUB-CHART 3: POCKET-APPS + CLASP INTERNAL SCHEMATIC (12N, 17E)
      // -----------------------------------------------------------------------
      "pocket-apps": {
        title: "pocket-apps v2 + Clasp Sub-Chart · Shipped Layer 3 Gateway & 8 Studio Workbenches",
        subtitle: "How 8 MIT-licensed static HTML/CSS/ES-Module micro-apps run securely over 127.0.0.1 pocket clasp without bundlers, CDNs, or Python imports.",
        width: 1700,
        height: 920,
        zones: [
          { x: 30, y: 40, w: 340, h: 840, label: "1. POCKET ENGINE & WORKSPACE ROOTS", color: "#f97316" },
          { x: 400, y: 40, w: 430, h: 840, label: "2. LAYER 3 · CLASP LOOPBACK GATEWAY (127.0.0.1)", color: "#0ea5e9" },
          { x: 860, y: 40, w: 810, h: 840, label: "3. LAYER 4 · EIGHT ZERO-BUILD STUDIO MICRO-APPLICATIONS (MIT)", color: "#10b981" }
        ],
        nodes: [
          { id: "pa-pocket", repo: "pocket", drill: "pocket", x: 55, y: 115, w: 290, h: 180, title: "↗ Portal: pocket_music Providers", tag: "176 Strict Public Capabilities", lines: ["Draft 2020-12 input/output JSON schemas", "additionalProperties: false enforcement", "Structured pocket.error/v3 + hints"], detail: "Clasp dispatches validated POST calls directly into Pocket’s public Python capability registry.", cmd: "pocket clasp --help" },
          { id: "pa-ws", repo: "external", x: 55, y: 365, w: 290, h: 185, title: "Authorized Workspace Roots", tag: "--workspace ALIAS=PATH[:ro]", lines: ["Multi-workspace aliases + read-only flags", ".wav / .flac media, .aural SQLite stores", "Content-addressed store_root directories"], detail: "Every file parameter and media stream is path-canonicalized and confined strictly inside declared workspace roots.", cmd: "pocket clasp --workspace main=./music --workspace ref=./archive:ro" },
          { id: "pa-design", repo: "pocket-apps", x: 55, y: 615, w: 290, h: 185, title: "Shared Pocket Studio UI System", tag: "shared/pocket-ui.css · pip.svg", lines: ["Atkinson Hyperlegible Next + monospace", "Archival paper, ink blue & terracotta clay", "4 CSS evidence pills: green/ochre/plum/teal"], detail: "scripts/sync_shared.py keeps pocket-ui.css byte-identical across all 8 standalone app folders (verified in CI).", cmd: "python3 scripts/sync_shared.py --check" },

          { id: "pa-clasp-sec", repo: "pocket-apps", x: 428, y: 105, w: 375, h: 210, title: "Clasp Security, Policy & Audit Guard", tag: "X-Pocket-CSRF · CSP · Policy Flags", lines: ["Per-process CSRF meta token + Origin/Sec-Fetch-Site", "CSP: default-src 'self' (zero external CDNs)", "--read-only, --allow-domain, --actor-kind-policy", "Ring-buffered /clasp/v1/audit call journal"], detail: "Blocks cross-origin drive-by requests and lets users mount untrusted or read-only micro-apps safely.", cmd: "pocket clasp --read-only --workspace ./music --apps-dir ./apps" },
          { id: "pa-clasp-sdk", repo: "pocket-apps", x: 428, y: 365, w: 375, h: 205, title: "Clasp HTTP Surface & ClaspClient SDK", tag: "GET /clasp/v1/client.mjs", lines: ["POST /clasp/v1/providers/<name>", "GET /clasp/v1/info & /clasp/v1/providers", "clasp.call(), listFiles(), newRequestId()"], detail: "Every micro-app starts with `import { ClaspClient } from '/clasp/v1/client.mjs'` — zero npm packages required.", cmd: "node --check apps/aural-lens/app.js" },
          { id: "pa-clasp-media", repo: "pocket-apps", x: 428, y: 620, w: 375, h: 180, title: "HTTP 206 Byte-Range Media Streamer", tag: "GET /clasp/v1/workspace/media/<path>", lines: ["Supports Range: bytes=... (206 Partial Content)", "Feeds <audio> scrubbing & Web Audio decode", "Playback never auto-writes a listener verdict"], detail: "Streams exact workspace PCM/WAV/FLAC bytes for instant timeline seeking and sample-accurate Web Audio pad decoding.", cmd: "pytest tests/test_apps_integration.py" },

          { id: "pa-app-lens", repo: "pocket-apps", x: 890, y: 95, w: 365, h: 215, title: "1. aural-lens (AURAL Lens)", tag: "Official · Domain: audio", lines: ["Build signal / musical / dj_prep .aural editions", "190px 2D canvas: dropouts, RMS/sub, beats, chords", "SHA-256 byte-matched audio seek & sibling diffs"], detail: "Calls aural_build, aural_inspect, aural_validate, aural_query, aural_tempo_summary, aural_cue_candidates, and aural_compare_editions.", cmd: "pocket clasp --workspace . --app-dir aural-lens=./apps/aural-lens" },
          { id: "pa-app-harm", repo: "pocket-apps", x: 1280, y: 95, w: 365, h: 215, title: "2. harmony-bench (Harmony & Voicing)", tag: "Official · harmony · midi · practice", lines: ["Rational-time chord sketcher + 3 jazz/modal presets", "220px spelled piano roll (winner_selected: false)", "Rhodes ref synth + confirmed human feedback/v2"], detail: "Enforces mandatory listening confirmation checkbox across >=2 compared voicings before recording pocket.practice-feedback/v2.", cmd: "pocket clasp --workspace . --app-dir harmony-bench=./apps/harmony-bench" },
          { id: "pa-app-stem", repo: "pocket-apps", x: 890, y: 350, w: 365, h: 215, title: "3. stem-bench (Stem & DSP Workbench)", tag: "Official · audio · dsp", lines: ["Live 20Hz–20kHz log-EQ Butterworth + M/S carver", "Catmull-Rom / libsoxr resample & RubberBand warp", "Offline local SAM Audio runner + A/B player grid"], detail: "Auto-probes inspect_dsp_capabilities on boot and writes sequential non-overwriting derivatives under stems/ and dsp/.", cmd: "pocket clasp --workspace . --app-dir stem-bench=./apps/stem-bench" },
          { id: "pa-app-pad", repo: "pocket-apps", x: 1280, y: 350, w: 365, h: 215, title: "4. pad-kit (Sample Zone & Pad Slicer)", tag: "Official · sample · audio", lines: ["Click/Shift+Click integer [start_frame, end_frame)", "Keys 1–8 Web Audio pads + 16-step rational grid", "Optimistic-CAS shift & Live 12.4.7 Drum Rack export"], detail: "Slices source audio without normalizing or resampling and exports bit-exact zone-N.wav + triggers.mid packages.", cmd: "pocket clasp --workspace . --app-dir pad-kit=./apps/pad-kit" },
          { id: "pa-app-exp", repo: "pocket-apps", x: 890, y: 605, w: 365, h: 205, title: "5. explorer (Contract Explorer)", tag: "Official · capability · artifact", lines: ["Search/filter all installed providers & schemas", "Auto-skeleton JSON runner + error/v3 hint viewer", "One-click ClaspClient snippet & 30-row audit table"], detail: "Live introspection workbench for tool builders authoring new Clasp micro-apps or debugging provider contracts.", cmd: "pocket clasp --workspace . --app-dir explorer=./apps/explorer" },
          { id: "pa-app-check", repo: "pocket-apps", x: 1280, y: 605, w: 365, h: 205, title: "6. audio-check (Starter Template)", tag: "Example · ~50 Lines MIT", lines: ["Minimal HTML + 51-line app.js reference app", "Lists workspace audio, runs identify_audio & plays"], detail: "Copy-pasteable MIT template showing how third-party developers can build custom Clasp apps in minutes.", cmd: "pocket clasp --workspace . --app-dir audio-check=./apps/audio-check" }
        ],
        edges: [
          { from: "pa-pocket", to: "pa-clasp-sec", kind: "bridge", label: "Schemas & error/v3" },
          { from: "pa-ws", to: "pa-clasp-sec", kind: "evidence", label: "Root-guarded paths" },
          { from: "pa-ws", to: "pa-clasp-media", kind: "audio", label: "Raw WAV / FLAC bytes" },
          { from: "pa-clasp-sec", to: "pa-clasp-sdk", kind: "bridge", label: "CSRF + policy gate" },
          { from: "pa-design", to: "pa-clasp-sdk", kind: "bridge", label: "pocket-ui.css + fonts" },
          { from: "pa-clasp-sdk", to: "pa-app-lens", kind: "bridge", label: "aural_* RPCs" },
          { from: "pa-clasp-sdk", to: "pa-app-harm", kind: "symbolic", label: "harmony_* & feedback" },
          { from: "pa-clasp-sdk", to: "pa-app-stem", kind: "audio", label: "stem_* & warp/resample" },
          { from: "pa-clasp-sdk", to: "pa-app-pad", kind: "symbolic", label: "sample_material_*" },
          { from: "pa-clasp-sdk", to: "pa-app-exp", kind: "bridge", label: "providers() & audit()" },
          { from: "pa-clasp-sdk", to: "pa-app-check", kind: "bridge", label: "identify_audio" },
          { from: "pa-clasp-media", to: "pa-app-lens", kind: "audio", label: "SHA-matched HTTP 206" },
          { from: "pa-clasp-media", to: "pa-app-harm", kind: "audio", label: "PCM16 Rhodes preview" },
          { from: "pa-clasp-media", to: "pa-app-stem", kind: "audio", label: "Source vs stem A/B" },
          { from: "pa-clasp-media", to: "pa-app-pad", kind: "audio", label: "WebAudio decodeAudioData" },
          { from: "pa-clasp-media", to: "pa-app-check", kind: "audio", label: "<audio> byte range" },
          { from: "pa-clasp-sdk", to: "pa-pocket", kind: "evidence", label: "Idempotent store writes" }
        ],
        journeys: [
          { id: "all", name: "All Clasp & Pocket-Apps Flows (17 Wires)", nodes: [], edges: [] },
          { id: "pa-j1", name: "Pad-Kit Flow · Workspace Audio → HTTP 206 WebAudio → Drum Rack Export", nodes: ["pa-ws", "pa-clasp-media", "pa-app-pad", "pa-clasp-sdk", "pa-pocket"], edges: [2, 14, 8, 16] }
        ]
      },

      // -----------------------------------------------------------------------
      // SUB-CHART 4: AMADEUS (9 RUST CRATES) INTERNAL SCHEMATIC (12N, 17E)
      // -----------------------------------------------------------------------
      "amadeus": {
        title: "amadeus v1.0.0 GA Sub-Chart · 13-Crate Algebraic Theory, Xenharmonics, Corpus, MCP & ML",
        subtitle: "Pure-Rust (#![forbid(unsafe_code)]) SL₂(ℤ) pitch algebra, dual-layer Score IR, Viterbi solvers, microtonal MPE codecs, zero-alloc AudioWorklet, and CLAP/VST3.",
        width: 1720,
        height: 920,
        zones: [
          { x: 30, y: 40, w: 400, h: 840, label: "1. AMADEUS-CORE ALGEBRAIC KERNEL", color: "#8b5cf6" },
          { x: 460, y: 40, w: 410, h: 840, label: "2. SOLVERS, SCORE DOM & TUNING SYSTEMS", color: "#a855f7" },
          { x: 900, y: 40, w: 380, h: 840, label: "3. CODECS (AMADEUS-IO) & SYNTH (AUDIO)", color: "#10b981" },
          { x: 1310, y: 40, w: 380, h: 840, label: "4. FIVE DELIVERY TARGETS & SIBLING PORTALS", color: "#0ea5e9" }
        ],
        nodes: [
          { id: "am-pitch", repo: "amadeus", x: 55, y: 100, w: 350, h: 170, title: "SL₂(ℤ) Spelled Pitch & Interval Lattice", tag: "amadeus-core::pitch · 4-Byte Copy", lines: ["Pitch { fifths: i16, octaves: i16 }, C0 = (0,0)", "[s; d] = [7 12; 4 7] · [f; o] (det = +1, O(1) math)", "Unbounded accidentals & proptest group laws"], detail: "Eliminates enharmonic lookup tables; resolves chromatic semitones, diatonic steps, letter names, and 12-TET MIDI in O(1) integer arithmetic.", cmd: "cargo test -p amadeus-core" },
          { id: "am-pcset", repo: "amadeus", x: 55, y: 315, w: 350, h: 165, title: "Post-Tonal PCSet(u16) & 12-Tone Serial", tag: "224 Allen Forte · 23 Z-Pairs · ToneRow", lines: ["Bitwise T_n / I_n, prime form & ICV [u8; 6]", "Morris M5/M7 multiplication & K/Kh complexes", "12×12 serial matrix & hexachordal combinatoriality"], detail: "Complete post-tonal set theory and 12-tone serialism engine inside a zero-allocation 16-bit bitmask.", cmd: "amadeus pc-set \"0 1 4 6\"" },
          { id: "am-rhythm", repo: "amadeus", x: 55, y: 525, w: 350, h: 160, title: "Exact Rational Time & Chord AST", tag: "Rational { num: i64, den: i64 }", lines: ["Zero-float-drift sorted Timeline<TimedEvent<T>>", "Zero-regex recursive-descent Chord parser", "Guitar/Bass/Ukulele Fretboard & piano ergonomics"], detail: "Immutable functional timelines avoid stateful bar-cursor mutation bugs.", cmd: "amadeus chord \"F#7#9b13\"" },

          { id: "am-harmony", repo: "amadeus", x: 488, y: 95, w: 355, h: 175, title: "PS13s1 Speller & Dialect Harmony", tag: "Dialect::{Classical, Jazz} · ADR-004", lines: ["David Meredith PS13s1 contextual MIDI speller", "24-state Viterbi local key-modulation tracker", "It+6/Fr+6/Ger+6/N6, cadences & Neo-Riemannian PLR"], detail: "Explicitly disambiguates Classical I6 (first-inversion triad) from Jazz I6 (major sixth chord) and finds BFS shortest Tonnetz paths.", cmd: "amadeus tonnetz Cmaj F#min" },
          { id: "am-viterbi", repo: "amadeus", x: 488, y: 310, w: 355, h: 180, title: "Viterbi Counterpoint & Figured Bass", tag: "counterpoint.rs · figured_bass.rs", lines: ["Viterbi DP voice-leader (Close/Drop2/3/Rootless/SATB)", "Fux 1st, 2nd & syncopated 4th Species solver", "Polynomial Baroque Figured Bass SATB (0 || 5ths/8ves)"], detail: "Deterministic dynamic-programming solvers guaranteeing optimal voice-leading parsimony and strict species counterpoint compliance.", cmd: "amadeus figured-bass \"C2:6 F2:4/2 G2:7 C2\"" },
          { id: "am-score", repo: "amadeus", x: 488, y: 525, w: 355, h: 145, title: "amadeus-score Hierarchical DOM", tag: "Score → Part → Measure → Voice", lines: ["Clefs, dynamics, articulations & cross-bar TieKind", "Lossless Score::from_timeline ↔ to_timeline"], detail: "Dual-layer IR (ADR-001): flat Timeline for fast math paired with hierarchical Score DOM for lossless MusicXML engraving.", cmd: "cargo test -p amadeus-score" },
          { id: "am-tuning", repo: "amadeus", x: 488, y: 700, w: 355, h: 145, title: "Historical & Xenharmonic Tunings", tag: "TuningSystem Trait (Pitch → Hz)", lines: ["12-TET, N-EDO, Spelled 19-EDO & 31-EDO", "5-Limit JI, Meantone, Werckmeister/Vallotti & Scala .scl"], detail: "Maps spelled SL₂(ℤ) pitches directly to exact comma-aware frequencies (distinguishing C# from Db in 31-EDO and Meantone!).", cmd: "amadeus play \"C4 E4 G4 B4\" --tuning ji5" },

          { id: "am-io", repo: "amadeus", x: 928, y: 140, w: 325, h: 225, title: "amadeus-io Pure-Rust Codecs", tag: "SMF · MPE ±0.35c · MusicXML · **kern", lines: ["Standard MIDI + PS13s1 spelled MIDI decode", "Microtonal MPE MIDI export (encode_mpe_midi_bytes)", "MusicXML round-trip, Humdrum **kern, .rntxt & LilyPond"], detail: "100% pure-Rust WASM-safe parsers and encoders with zero C/C++ library dependencies.", cmd: "amadeus analyze-file ./bach.krn" },
          { id: "am-audio", repo: "amadeus", x: 928, y: 430, w: 325, h: 225, title: "amadeus-audio Zero-Asset Synth", tag: "7 Chebyshev/FM Patches + 4 Grooves", lines: ["Rhodes, Piano, Bass, Sax, Trumpet, Guitar, Vibes", "Swing, Bossa, BoomBap & BalladBrushes drums", "Studio reverb + optional rustysynth .sf2 & rodio"], detail: "Renders realistic multi-instrument ensemble auditions in memory or to WAV with custom TuningSystem support.", cmd: "amadeus play-prog \"Cm9 Fm9 Dm7b5 G7alt\"" },

          { id: "am-targets", repo: "amadeus", x: 1338, y: 95, w: 325, h: 215, title: "amadeus-mcp (10), Corpus (32) & SDKs", tag: "amadeus-mcp · corpus · py · wasm (v1.0.0)", lines: ["14-command CLI + frozen Python abi3 classes", "@rpalermodrums/amadeus npm + 2 browser studios", "Lockstep tri-target architecture (ADR-013)"], detail: "Exposes identical Pitch + Interval operators and score analysis to Rust, Python, and TypeScript developers.", cmd: "python3 -c \"import amadeus; print(amadeus.Chord('Cmaj9'))\"" },
          { id: "am-rt-plug", repo: "amadeus", x: 1338, y: 350, w: 325, h: 205, title: "6-Bus Worklet v2, GUI Plug & amadeus-ml", tag: "49.8KB 6-Bus · 60fps MTS-ESP · WAV→Score", lines: ["16-voice C-ABI WASM AudioWorklet (no COOP/COEP)", "nih-plug CLAP/VST3 live MPE & PLR harmonizer", "Zero-alloc per-key NoteOff tracking (0 stuck notes)"], detail: "Brings algebraic voice-leading and comma-exact 31-EDO / 5-Limit JI microtonality directly into any DAW or browser.", cmd: "cargo build --manifest-path crates/amadeus-plug/Cargo.toml" },
          { id: "am-portal-barry", repo: "barry", drill: "barry", x: 1338, y: 600, w: 325, h: 210, title: "↗ Portal: barry & dsp-lab", tag: "barry → amadeus · MPE → dsp-lab", lines: ["Barry layers Q₄ 6th-Dim jazz doctrine one-way", "Dual-Lens benchmarks Amadeus vs. Barry per bar", "MPE streams drive DSP-Lab’s real-time PolySynth"], detail: "Click “Sub-Chart ↘” to drill directly into Barry’s 25-module jazz harmonic & melodic superset.", cmd: "barry compare --benchmark all-the-things" }
        ],
        edges: [
          { from: "am-pitch", to: "am-harmony", kind: "symbolic", label: "O(1) spelled intervals" },
          { from: "am-pitch", to: "am-tuning", kind: "symbolic", label: "Spelled (f, o) → Hz" },
          { from: "am-pcset", to: "am-harmony", kind: "symbolic", label: "Forte & ICV metrics" },
          { from: "am-rhythm", to: "am-viterbi", kind: "symbolic", label: "Chord spans & Timeline" },
          { from: "am-rhythm", to: "am-score", kind: "symbolic", label: "Bidirectional IR" },
          { from: "am-harmony", to: "am-viterbi", kind: "symbolic", label: "Local keys & functions" },
          { from: "am-viterbi", to: "am-score", kind: "symbolic", label: "4-part voiced Score" },
          { from: "am-score", to: "am-io", kind: "symbolic", label: "MusicXML / **kern / .ly" },
          { from: "am-tuning", to: "am-io", kind: "symbolic", label: "MPE pitch-bend ±0.35c" },
          { from: "am-tuning", to: "am-audio", kind: "audio", label: "Exact microtonal Hz" },
          { from: "am-viterbi", to: "am-audio", kind: "audio", label: "Voiced ensemble events" },
          { from: "am-io", to: "am-targets", kind: "symbolic", label: "WASM & PyO3 codecs" },
          { from: "am-audio", to: "am-targets", kind: "audio", label: "Stereo Float32 / WAV" },
          { from: "am-tuning", to: "am-rt-plug", kind: "symbolic", label: "Live MPE & note_on_hz" },
          { from: "am-harmony", to: "am-rt-plug", kind: "symbolic", label: "Evans Rootless & PLR" },
          { from: "am-pitch", to: "am-portal-barry", kind: "symbolic", label: "amadeus_core crate" },
          { from: "am-rt-plug", to: "am-portal-barry", kind: "bridge", label: "MPE → DSP-Lab / DAWs" }
        ],
        journeys: [
          { id: "all", name: "All Amadeus Internal Flows (17 Wires)", nodes: [], edges: [] },
          { id: "am-j1", name: "Microtonal Path · SL₂(ℤ) Pitch → 31-EDO/JI Tuning → MPE & CLAP Plugin", nodes: ["am-pitch", "am-tuning", "am-io", "am-rt-plug", "am-portal-barry"], edges: [1, 8, 13, 16] }
        ]
      },

      // -----------------------------------------------------------------------
      // SUB-CHART 5: BARRY (25 MODULES + 8 APPS) INTERNAL SCHEMATIC (13N, 18E)
      // -----------------------------------------------------------------------
      "barry": {
        title: "barry v1.0.0 GA Sub-Chart · 7 Crates, 37 Modules, 12 PWA Studios, WebRTC Jam, MCP/ML & Tauri",
        subtitle: "From 3 Diminished Parents & the 48-vertex Q₄ Hypercube to Monk Bipolar X-Ray, Bebop Parity, Impro-Visor PCFGs, Weimar MLUs, Dual-Lens, and 10-Ch Web MIDI.",
        width: 1760,
        height: 940,
        zones: [
          { x: 30, y: 40, w: 380, h: 860, label: "1. CHROMATIC GENESIS, Q₄ & MONK LATTICE", color: "#f59e0b" },
          { x: 440, y: 40, w: 420, h: 860, label: "2. 6TH-DIM SCALES, BORROWING & BEBOP PARITY", color: "#eab308" },
          { x: 890, y: 40, w: 410, h: 860, label: "3. ENSEMBLE, WEIMAR, JAM & DUAL-LENS", color: "#8b5cf6" },
          { x: 1330, y: 40, w: 400, h: 860, label: "4. EIGHT WEB STUDIOS, CLAP & 10-CH MIDI", color: "#0ea5e9" }
        ],
        nodes: [
          { id: "ba-amadeus", repo: "amadeus", drill: "amadeus", x: 55, y: 95, w: 330, h: 145, title: "↗ Portal: amadeus Foundation", tag: "amadeus-core · score · io · audio", lines: ["Provides SL₂(ℤ) pitches, Rationals & Score DOM", "Supplies FM ensemble synth & Classical/PLR lens"], detail: "Barry depends strictly one-way on Amadeus and re-exports amadeus types seamlessly in Rust and Python.", cmd: "cargo tree -p barry-core" },
          { id: "ba-q4", repo: "barry", x: 55, y: 280, w: 330, h: 185, title: "Chromatic Genesis & Q₄ Hypercube", tag: "genesis.rs · lattice.rs · 48 Vertices", lines: ["1 Chromatic → 2 Whole-Tone → 3 Dim7 Parents", "Q₄ = {0,1}⁴ Hamming weights: 1 Dim7 · 4 Dom7", "('Four Brothers') · 4 Min6 · 2 Dom7♭5 · 4 Maj6"], detail: "Exhaustively proved in tests/proofs.rs across all 3×16 = 48 vertices plus 8 Upper-Structure Triads per dominant.", cmd: "barry lattice G7" },
          { id: "ba-monk", repo: "barry", x: 55, y: 505, w: 330, h: 175, title: "Bipolar {-1,0,+1}⁴ & Monk X-Ray", tag: "theory.rs · rosetta.rs", lines: ["Monk 'Retained Borrow' semitone rub proof corpus", "explain_any_voicing (any 2–10 note chord)", "Rosetta Stone: 14 Berklee modes + Fr+6/Ger+6/N6"], detail: "Translates conventional modal and classical chromatic harmony back to Barry’s 3-parent diminished geometry.", cmd: "barry monk --study 1" },
          { id: "ba-charts", repo: "barry", x: 55, y: 715, w: 330, h: 145, title: "Clean-Room Chart Interop (ADR-014)", tag: "irealb:// (obfusc50) · Impro-Visor .ls", lines: ["Native BYO iReal Pro & .ls parser/exporter", "Zero bundled copyrighted Real Book packs"], detail: "Lets players import their own lead sheets while keeping the MIT/Apache-2.0 repo 100% clean-room compliant.", cmd: "barry import-chart \"irealb://...\"" },

          { id: "ba-sixth", repo: "barry", x: 468, y: 95, w: 365, h: 185, title: "Four 8-Note Scales of Chords", tag: "sixth_dim.rs · borrowing.rs", lines: ["Maj6Dim, Min6Dim, Dom7Dim & T₆ Dom7♭5Dim", "Close, Drop-2, Drop-3, Drop-2&4 & Kingstone guitar", "Important Minor (m6 on 5th) & Tritone’s Minor (♭2)"], detail: "Replaces static chord blocks with living 8-note tonic-alternating-with-passing-diminished harmonic scales.", cmd: "barry cycle \"C6\" --spread drop2" },
          { id: "ba-move", repo: "barry", x: 468, y: 315, w: 365, h: 175, title: "Borrowing, Viterbi & Movement DSL", tag: "movement.rs · voicings.rs", lines: ["1/2/3-note neighbor borrows & contrary cycles", "Viterbi DP Barry melody harmonizer & Evans/Quartal", "Movement Mini-DSL: +1, c(+1,-1), b1..b3, [...]"], detail: "Compact pattern algebra driving inner-voice motion under static melody notes and live-coded @strudel/core cycles.", cmd: "barry pattern \"C6\" \"+1 b1 c(+1,-1) [0 +1]\"" },
          { id: "ba-bebop", repo: "barry", x: 468, y: 525, w: 365, h: 170, title: "Downbeat-Locked Bebop Parity Engine", tag: "melody.rs · workshop.rs", lines: ["Proved odd {1,3} vs even {0,2} half-step rules", "Octave-drop pivot_arpeggio, 5432 & enclosures", "100% chord tones land on strong beats"], detail: "Encodes Barry Harris’s exact chromatic passing-tone insertion rules from every scale degree.", cmd: "barry descend \"G7\" --degree 5" },
          { id: "ba-pcfg", repo: "barry", x: 468, y: 725, w: 365, h: 145, title: "Impro-Visor PCFGs & Taste Critic", tag: "grammar.rs · soloist.rs · taste.rs", lines: ["BarryBebop, BirdParker, MilesSpace, ColtraneDigital", "learn_grammar_from_notes + Woody Shaw GO HARD"], detail: "Learns a playable probabilistic grammar directly from a user’s live MIDI take and scores breathing space & parity.", cmd: "barry solo \"Dm7 G7 Cmaj7\" --style bird" },

          { id: "ba-ens", repo: "barry", x: 918, y: 95, w: 355, h: 175, title: "5-Horn Supersax & Solo Piano", tag: "ensemble.rs · solo_piano.rs", lines: ["5-Horn Supersax Block Soli (Bari -8va lead double)", "Locked-Hands & CleanBarry / MonkBite 2-hand piano"], detail: "Arranges single-note bebop lines automatically into full 5-part saxophone soli or 2-hand stride/locked-hands piano.", cmd: "barry reharm \"Cmaj7 A7 Dm7 G7\"" },
          { id: "ba-jam", repo: "barry", x: 918, y: 310, w: 355, h: 185, title: "Continuous Jam & Trading-4s Coach", tag: "jam.rs · practice.rs", lines: ["6 comping styles (Swing, Bossa, BoomBap, 10th Rub)", "Reactive Trading-4s call-and-response + 8-pad MPC", "Weimar Jazzomat MLU contour & entropy profiler"], detail: "Listens to the player’s 4-bar MIDI solo, extracts motifs/grammar, and trades back an idiomatic 4-bar response.", cmd: "barry weimar ./my_solo.mid" },
          { id: "ba-dual", repo: "barry", x: 918, y: 540, w: 355, h: 215, title: "Head-to-Head Dual-Lens Analyzer", tag: "dual_lens.rs · 6 Genre Benchmarks", lines: ["Runs Amadeus (Roman/Berklee/PLR) vs Barry per bar", "Tags bars: Convergent | BarryCollapse | AmadeusInsight", "Benchmarks: Giant Steps, Chopin Em, Bach, Monk"], detail: "Empirically demonstrates where Barry’s ii→V single-dominant collapse simplifies complex progressions and where Classical/PLR shines.", cmd: "barry compare --benchmark chopin-em" },

          { id: "ba-web8", repo: "barry", x: 1358, y: 95, w: 345, h: 265, title: "12 Offline-PWA Studios, Jam Room & Tauri", tag: "jam.html WebRTC · 6-Stem Mixer · Tauri v2", lines: ["1. Monk & Q₄ Studio · 2. Endless Jazz & MPC Radio", "3. Live WebMIDI Trading-4s · 4. Dual-Lens Studio", "5. Rosetta Stone · 6. 11-Chapter Story Guide", "7. Future Vision · 8. 14-ADR Tradeoff Workbench"], detail: "Full client-side Rust→WASM jazz conservatory and jam station running in the browser with zero backend server.", cmd: "npx serve packages/barry-ts/demo" },
          { id: "ba-plug-midi", repo: "barry", x: 1358, y: 405, w: 345, h: 220, title: "60fps barry-plug, barry-mcp & barry-ml", tag: "4D Q₄ GUI · 10 MCP Tools · Masked Sidecar", lines: ["Live Drop-2 6th-Dim Harmonizer + auto passing Dim7", "1/2-Note Borrow, 5-Horn Supersax & Scale Snap", "10-Ch Web MIDI (Ch1 Bass, Ch2 Comp, Ch3–7 Horns...)"], detail: "Routes real-time multi-channel MIDI straight into Ableton Live, hardware synths, Kiln .vital patches, or DSP-Lab.", cmd: "cargo build --manifest-path crates/barry-plug/Cargo.toml" },
          { id: "ba-py-cli", repo: "barry", x: 1358, y: 665, w: 345, h: 195, title: "barry-cli (23 Cmds) & barry-py Wheel", tag: "Single-Import barry-harmony PyO3", lines: ["Compiles amadeus-py + barry-py in one cdylib", "Zero cross-extension PyO3 downcast friction", "Exports .mid / MusicXML across seam to Pocket"], detail: "`import barry` gives Python scripts full algebraic + Barry Harris + Weimar + audio synthesis access in one package.", cmd: "python3 -c \"import barry; print(barry.Chord('G7alt'))\"" }
        ],
        edges: [
          { from: "ba-amadeus", to: "ba-q4", kind: "symbolic", label: "SL₂(ℤ) Pitch & PCSet" },
          { from: "ba-amadeus", to: "ba-dual", kind: "symbolic", label: "Roman / PLR / L1 lens" },
          { from: "ba-q4", to: "ba-monk", kind: "symbolic", label: "Q₄ → {-1,0,+1}⁴" },
          { from: "ba-q4", to: "ba-sixth", kind: "symbolic", label: "Tonic + passing Dim7" },
          { from: "ba-monk", to: "ba-dual", kind: "symbolic", label: "Rosetta & X-Ray" },
          { from: "ba-charts", to: "ba-jam", kind: "symbolic", label: "Parsed chord changes" },
          { from: "ba-sixth", to: "ba-move", kind: "symbolic", label: "8-note chord scales" },
          { from: "ba-sixth", to: "ba-bebop", kind: "symbolic", label: "Dominant/Tonic targets" },
          { from: "ba-bebop", to: "ba-pcfg", kind: "symbolic", label: "Parity-checked cells" },
          { from: "ba-move", to: "ba-ens", kind: "symbolic", label: "Viterbi harmonized lead" },
          { from: "ba-pcfg", to: "ba-jam", kind: "symbolic", label: "Taste-scored solos" },
          { from: "ba-ens", to: "ba-jam", kind: "symbolic", label: "5-Horn & Piano parts" },
          { from: "ba-sixth", to: "ba-dual", kind: "symbolic", label: "ii→V dominant collapse" },
          { from: "ba-jam", to: "ba-web8", kind: "audio", label: "WASM radio & Trading-4s" },
          { from: "ba-dual", to: "ba-web8", kind: "symbolic", label: "dual-lens.html diffs" },
          { from: "ba-sixth", to: "ba-plug-midi", kind: "symbolic", label: "Live Drop-2 & Supersax" },
          { from: "ba-jam", to: "ba-plug-midi", kind: "symbolic", label: "10-Ch Web MIDI stream" },
          { from: "ba-dual", to: "ba-py-cli", kind: "symbolic", label: "23 CLI cmds & PyO3" }
        ],
        journeys: [
          { id: "all", name: "All Barry Internal Flows (18 Wires)", nodes: [], edges: [] },
          { id: "ba-j1", name: "Live Jam Flow · Q₄ 6th-Dim + Bebop PCFG → 5-Horn Jam → 10-Ch Web MIDI", nodes: ["ba-q4", "ba-sixth", "ba-bebop", "ba-pcfg", "ba-jam", "ba-plug-midi"], edges: [3, 7, 8, 10, 16] }
        ]
      },

      // -----------------------------------------------------------------------
      // SUB-CHART 6: KILN (ZERO-SAMPLE SOUND LAB) INTERNAL SCHEMATIC (12N, 17E)
      // -----------------------------------------------------------------------
      "kiln": {
        title: "kiln v0.5.0 Sub-Chart · 11 Physical Engines, Native Rust CLAP/VST3, CMA-ES, Worklet & kiln-mcp",
        subtitle: "Closed ear-guided sound-design loop: Declarative Recipes → 5-Stage Physical DSP Graph → Open .vital / Serum 2 Hosts → Multi-Res STFT Eval & Listening Room.",
        width: 1740,
        height: 920,
        zones: [
          { x: 30, y: 40, w: 360, h: 840, label: "1. RECIPES, PATCHSPEC & EXCITERS", color: "#f43f5e" },
          { x: 420, y: 40, w: 430, h: 840, label: "2. RESONATORS, NONLINEARITY & SPACE", color: "#fb7185" },
          { x: 880, y: 40, w: 410, h: 840, label: "3. FIVE ENGINES & SYNTH HOST ADAPTERS", color: "#f59e0b" },
          { x: 1320, y: 40, w: 390, h: 840, label: "4. QUANTITATIVE EARS, ROOM & SEAM", color: "#10b981" }
        ],
        nodes: [
          { id: "ki-recipes", repo: "kiln", x: 55, y: 105, w: 310, h: 190, title: "PatchSpec [0,1]ᴰ & 11 Physical Engines", tag: "Challenges 01–11 + 5-Stem Ensemble Critic", lines: ["5 JSON recipes (foley, drums, rhodes, vocal, kick)", "Normalized [0,1]ᴰ unit vector contract for CMA-ES", "Continuous Macro, Velocity & Sigh curves"], detail: "Separates human-readable physical parameters (Hz, ms, dB) from engine code and future pycma black-box optimization.", cmd: "kiln list --json" },
          { id: "ki-exciter", repo: "kiln", x: 55, y: 355, w: 310, h: 225, title: "Stage 1 · Physical Exciters", tag: "kiln.dsp · Zero Sample Files", lines: ["Clockwork wood/brass ticks & rain micro-taps", "3.5ms fleshy palm thump vs 0.8ms conga whip", "18ms wool-felt (pp) → 2ms rubber hammer + damper", "Band-limited glottal pulse + pre-formant breath"], detail: "Crucially injects breath noise BEFORE vocal tract filters and models hammer/damper mechanics on a separate physical bus.", cmd: "kiln render hand_drums --out ./renders/drums --quick" },
          { id: "ki-phase", repo: "kiln", x: 55, y: 635, w: 310, h: 185, title: "Cumulative-Phase Sub Integrator", tag: "techno_kick · <120 Hz Mono Lock", lines: ["3-stage pitch drop → exact phase-stitched sub", "5 club archetypes (Berghain, 909, Industrial, Dub, FM)", "Guarantees sub mono_correlation >= 0.99"], detail: "Eliminates phase cancellation between kick transient and rolling warehouse rumble/bassline.", cmd: "kiln render techno_kick --out ./renders/kick" },

          { id: "ki-resonator", repo: "kiln", x: 448, y: 95, w: 375, h: 230, title: "Stage 2 · Modal, Helmholtz & Formants", tag: "modal_bank · formant_bank · FM Tine", lines: ["Clamped 2-pole damped modal filters (kalimba→glass→cloud)", "4ms delayed 78 Hz Helmholtz djembe goblet air boom", "Parallel animated F1/F2/F3 filters (ahh → ohh → uhh)", "1:1 woody + 7:1 glassy tine + 2:1/3:1 excursion FM"], detail: "Heavily damps 690–1680 Hz rawhide modes on Conga Slap so it cracks like leather instead of ringing like a metallic bell.", cmd: "kiln render vocal_pad --out ./renders/vocal" },
          { id: "ki-nonlin", repo: "kiln", x: 448, y: 370, w: 375, h: 190, title: "Stage 3 · Energy-Coupled Nonlinearity", tag: "soft_tube · Excursion Pickup Bark", lines: ["Asymmetric tanh(x + asym·x²) even-harmonic tube", "0–220ms attack-only Fender Twin pickup bark (ff)", "Split-band >95 Hz industrial wavefolder over pure sub"], detail: "Hard Rhodes strikes bark fiercely on attack and naturally relax into clean bell sustain as tine excursion decays.", cmd: "kiln render velocity_rhodes --out ./renders/rhodes" },
          { id: "ki-space", repo: "kiln", x: 448, y: 605, w: 375, h: 195, title: "Stage 4 · Studio Room & Tape Drift", tag: "studio_room · tape_drift · place_add", lines: ["Pure-SciPy Schroeder stereo reverb (0-GPL default)", "Optional pedalboard.Reverb when [vst] installed", "Fractional-delay 0.45Hz wow & 4.3Hz flutter + ramps"], detail: "Grounds dry physical resonators in stereo air and subtle analog pitch drift without requiring external plugins.", cmd: "kiln render foley_morph --out ./renders/foley --no-serum2" },

          { id: "ki-vital", repo: "kiln", x: 908, y: 100, w: 355, h: 220, title: "Vital 1.5.5 Open JSON Emitter", tag: "kiln.hosts.vital · Pure Stdlib MIT", lines: ["4 presets: warm_tape_cloud, sighing_vocal_pad,", "techno_sub_kick, dusty_rhodes_bell", "Exact MIDI-semitone cutoff & t**0.25 envelope scaling", "Uses Vital’s built-in Formant filter model 5.0"], detail: "Emits schema-validated UTF-8 .vital JSON presets directly playable in Vital with zero GPL C++ linkage.", cmd: "kiln export-vital dusty_rhodes_bell --out ./rhodes.vital" },
          { id: "ki-serum", repo: "kiln", x: 908, y: 370, w: 355, h: 205, title: "Optional Serum 2 VST3 Host", tag: "kiln.hosts.serum2 · Lazy [vst] Extra", lines: ["Isolates GPL-3.0 spotify/pedalboard to lazy import", "Deterministic state reset + SERUM2_PATCHES dicts", "Clean Serum2UnavailableError → native DSP fallback"], detail: "Core `pip install .` pulls zero GPL dependencies while studio machines with Serum2.vst3 get hybrid VST chord clouds.", cmd: "kiln list" },
          { id: "ki-opt-next", repo: "kiln", x: 908, y: 620, w: 355, h: 185, title: "CMA-ES Match, Translate & Rust CLAP/VST3", tag: "kiln.opt · translate · KilnSynth.clap/.vst3", lines: ["Derivative-free pycma target-WAV patch matching", "Planned kiln-mcp closed-loop agentic server", "Faust .dsp (Faust Exception) → MIT CLAP plugins"], detail: "Optimizes non-differentiable physical models and Vital/Serum patches directly over Multi-Resolution STFT + envelope loss.", cmd: "pytest" },

          { id: "ki-eval", repo: "kiln", x: 1348, y: 100, w: 335, h: 225, title: "kiln.eval · Quantitative Ears", tag: "AudioReport · Multi-Res STFT Loss", lines: ["RMS/peak/crest, DC, clipping, attack_ms, harmonicity", "5-band dB (sub/low_mid/mid/presence/air = AURAL vocab)", "evaluate_velocity_expressiveness (pp→ff monotonicity)", "Pure-SciPy Multi-Res STFT (256, 512, 1024, 2048)"], detail: "Catches metallic ringing, flat velocity curves, DC offset, and stereo phase cancellation before human listening.", cmd: "kiln eval ./renders/vocal/01_vowel_morph_ahh_ohh_uhh.wav" },
          { id: "ki-room", repo: "kiln", x: 1348, y: 375, w: 335, h: 195, title: "kiln serve, <3ms Worklet, .sfz & kiln-mcp", tag: "AudioWorklet · .sfz v2 Baker · 11 MCP Tools", lines: ["Precomputed waveform peaks & clickable cue pills", "Instant WAV/MP3 toggle & A/B loop controls", "Browser localStorage ear-audit notes JSON export"], detail: "Metrics catch acoustic defects; human ears decide musicality in a zero-server local HTML room.", cmd: "kiln room --dir ./renders" },
          { id: "ki-portal-aural", repo: "aural", drill: "aural", x: 1348, y: 615, w: 335, h: 195, title: "↗ Portal: AURAL & pocket Seam", tag: "24-bit WAV + manifest.json + .vital", lines: ["Zero cross-repo Python imports or copyleft leak", "AURAL hashes & indexes rendered 24-bit stems", "Pad-Kit & Thread assemble renders into Live 12"], detail: "Click “Sub-Chart ↘” to follow Kiln’s rendered WAVs into AURAL’s Layer 1 recording evidence store.", cmd: "pocket aural-build --spec @from_kiln.json" }
        ],
        edges: [
          { from: "ki-recipes", to: "ki-exciter", kind: "preset", label: "Macro & velocity curves" },
          { from: "ki-recipes", to: "ki-vital", kind: "preset", label: "Normalized params" },
          { from: "ki-recipes", to: "ki-serum", kind: "preset", label: "SERUM2_PATCHES" },
          { from: "ki-exciter", to: "ki-resonator", kind: "audio", label: "Broadband / glottal energy" },
          { from: "ki-phase", to: "ki-nonlin", kind: "audio", label: "Phase-locked kick + sub" },
          { from: "ki-resonator", to: "ki-nonlin", kind: "audio", label: "Pitched body & formants" },
          { from: "ki-nonlin", to: "ki-space", kind: "audio", label: "Tube & bark harmonics" },
          { from: "ki-serum", to: "ki-space", kind: "audio", label: "Hybrid VST chord cloud" },
          { from: "ki-space", to: "ki-eval", kind: "audio", label: "24-bit 48kHz WAV" },
          { from: "ki-eval", to: "ki-recipes", kind: "evidence", label: "Pass N+1 refinement" },
          { from: "ki-eval", to: "ki-opt-next", kind: "preset", label: "Multi-Res STFT loss" },
          { from: "ki-space", to: "ki-room", kind: "audio", label: "Peaks + cue manifest" },
          { from: "ki-eval", to: "ki-room", kind: "evidence", label: "5-band & attack metrics" },
          { from: "ki-room", to: "ki-recipes", kind: "evidence", label: "Human ear-test JSON" },
          { from: "ki-space", to: "ki-portal-aural", kind: "audio", label: "Immutable 24-bit WAV" },
          { from: "ki-vital", to: "ki-portal-aural", kind: "preset", label: ".vital preset catalog" },
          { from: "ki-opt-next", to: "ki-recipes", kind: "preset", label: "Top-3 CMA-ES patches" }
        ],
        journeys: [
          { id: "all", name: "All Kiln Internal Flows (17 Wires)", nodes: [], edges: [] },
          { id: "ki-j1", name: "Closed Ear Loop · Recipe → Exciter/Resonator/Tube/Room → STFT Eval → Room", nodes: ["ki-recipes", "ki-exciter", "ki-resonator", "ki-nonlin", "ki-space", "ki-eval", "ki-room"], edges: [0, 3, 5, 6, 8, 12, 13] }
        ]
      },

      // -----------------------------------------------------------------------
      // SUB-CHART 7: DSP-LAB (C++20 + RUST PARITY) INTERNAL SCHEMATIC (12N, 17E)
      // -----------------------------------------------------------------------
      "dsp-lab": {
        title: "dsp-lab Sub-Chart (Waves 1–7 Complete) · Real-Time C++20/Rust, 8×8 FDN, Sinc/PVoc & Gates E3–E9",
        subtitle: "Zero-dependency, zero-allocation synthesis, analog WDF/ZDF modeling, physical Karplus-Strong, overlap-add STFT, RTSan gates, JUCE 8 plugins, and SAB AudioWorklet.",
        width: 1740,
        height: 920,
        zones: [
          { x: 30, y: 40, w: 350, h: 840, label: "1. MPE INPUTS, PRESETS & CONCURRENCY", color: "#06b6d4" },
          { x: 410, y: 40, w: 440, h: 840, label: "2. TWIN ZERO-DEP DSP VOICE & FX GRAPH", color: "#0ea5e9" },
          { x: 880, y: 40, w: 410, h: 840, label: "3. HARD RT SAFETY & <1e-7 PARITY GATES", color: "#10b981" },
          { x: 1320, y: 40, w: 390, h: 840, label: "4. FIVE NATIVE, PLUGIN, PYTHON & WEB TARGETS", color: "#8b5cf6" }
        ],
        nodes: [
          { id: "dl-preset", repo: "dsp-lab", x: 55, y: 100, w: 300, h: 185, title: "dsplab.preset/v1 & ModMatrix", tag: "4 Factory JSON Presets · POD", lines: ["warm_pad, acid_lead, glass_freeze, detuned_brass", "Compile-time FixedModMatrix<8> (0 heap allocs)", "Routes Env / LFO / Velocity → Cutoff / Res / Drive"], detail: "Single flat numeric JSON schema shared losslessly across C++20, Rust, Python, JUCE 8, and URL-hash browser patches.", cmd: "cat presets/warm_pad.json" },
          { id: "dl-mpe", repo: "amadeus", drill: "amadeus", x: 55, y: 340, w: 300, h: 195, title: "↗ Portal: MPE & MIDI Control", tag: "setNoteExpression · WebMIDI · CLAP", lines: ["pitchBendSemis (microtonal MPE from Amadeus)", "timbre (-1..1 → ±2 octaves cutoff offset)", "pressure (0..1 → resonance & gain boost)"], detail: "Consumes MPE per-note expression emitted by amadeus-io / amadeus-plug, WebMIDI controllers, or the browser X/Y pad.", cmd: "node adapters/typescript/src/demo-node.ts" },
          { id: "dl-ring", repo: "dsp-lab", x: 55, y: 590, w: 300, h: 210, title: "Wait-Free Lock-Free Concurrency", tag: "SpscRingBuffer<T,N> · TripleBuffer<T>", lines: ["Cache-line-padded wait-free SPSC telemetry stream", "TripleBuffer latest-snapshot parameter handoff", "SharedArrayBuffer Atomics.store/load in WASM"], detail: "Passes UI parameters in and 60fps oscilloscope waveforms out without ever locking or allocating on the audio thread.", cmd: "(cd rust && cargo test --test rt_no_alloc)" },

          { id: "dl-osc", repo: "dsp-lab", x: 438, y: 95, w: 385, h: 185, title: "PolySynth & SIMD UnisonOscillator", tag: "PolyBLEP · 4-Lane SimdFloat4", lines: ["Anti-aliased Sine/Saw/Square + 1–7 stereo unison", "Golden-ratio phase spread & constant-power pan", "ARM NEON / SSE2 SimdFloat4 + release-first steal"], detail: "Preserves bit-exact 1-voice parity between C++ SIMD and Rust planar 64-sample chunked processing.", cmd: "./rust/target/release/dsp-cli" },
          { id: "dl-filters", repo: "dsp-lab", x: 438, y: 315, w: 385, h: 205, title: "ZDF Ladder, TPT SVF & WDF Clipper", tag: "LadderFilter · Oversampler<N> · WDF", lines: ["12 dB TptSvf & 24 dB 4-pole ZDF Moog Ladder", "Mystran tanh nonlinearity + denormal protection", "2x/4x Oversampler<N> + WdfDiodeClipper scattering"], detail: "Models passive RC + antiparallel diode clipping via Wave Digital Filter wave-scattering equations with zero allocations.", cmd: "./build/cpp/cli/dsp_offline_compare" },
          { id: "dl-phys-stft", repo: "dsp-lab", x: 438, y: 555, w: 385, h: 245, title: "8×8 FDN FX, 16-Zone Sampler & Dual-Clock", tag: "FdnReverb8 · SampleZoneEngine · Transport E9", lines: ["KarplusStrongString fractional-delay waveguide", "Interpolated StereoDelay + pre-allocated buffers", "Zero-alloc StftProcessor (Gate, Freeze, Robotize)", "Zero-cost static Series<A,B> & dynamic FxChain"], detail: "Composes time-domain physical waveguides and frequency-domain spectral freeze/robotize stages inside a single zero-alloc graph.", cmd: "./build/cpp/cli/dsp_render_cli demo_chord.wav" },

          { id: "dl-rtsan", repo: "dsp-lab", x: 908, y: 120, w: 355, h: 225, title: "Hard Real-Time Safety Verification", tag: "[[clang::nonblocking]] · RTSan · rt_no_alloc", lines: ["C++ DSPLAB_NONBLOCKING + -fsanitize=realtime", "Rust custom #[global_allocator] counting harness", "Asserts 0 bytes allocated across process/note/STFT"], detail: "Compile-time and CI-enforced guarantee that no malloc, free, mutex, or syscall ever touches a real-time render callback.", cmd: "ctest --test-dir build --output-on-failure" },
          { id: "dl-parity", repo: "dsp-lab", x: 908, y: 410, w: 355, h: 235, title: "Identical extern \"C\" ABI & <1e-7 Parity", tag: "cpp/core C-ABI ↔ rust/dsp-ffi cdylib", lines: ["Both languages export identical dsplab_synth_* symbols", "Cross-checked sample-by-sample in Python test suite", "Verified < 1e-7 max float delta across all modules"], detail: "Proves C++20 and Rust can implement complex nonlinear filters, unison, MPE, and STFT to near-machine-epsilon equivalence.", cmd: "python3 adapters/python/tests/test_adapter.py" },

          { id: "dl-juce", repo: "dsp-lab", x: 1348, y: 95, w: 335, h: 180, title: "JUCE 8 Plugin & CoreAudio Engine", tag: "AU · VST3 · CLAP · dsp_rt_engine", lines: ["Standalone native macOS CoreAudio real-time host", "JUCE 8 + clap-juce-extensions polyphonic plugin"], detail: "Loads directly in Ableton Live 12, Logic Pro, Bitwig, or Reaper alongside amadeus-plug and barry-plug.", cmd: "cmake -B build-plugin -G Ninja -DDSP_LAB_BUILD_PLUGIN=ON" },
          { id: "dl-py", repo: "dsp-lab", x: 1348, y: 315, w: 335, h: 195, title: "Kaiser Sinc/PVoc, BS.1770-4 & Gates E3–E7", tag: "dsplab_sinc · aural_measure · dsplab_ref/v1", lines: ["backend='rust' | 'cpp' runtime toggle via ctypes", "Timed MIDI + block automation + ProcessorChain", "O(1)-memory chunked 16-bit PCM WAV streaming"], detail: "Offline rendering and regression bench outputting WAVs ready for AURAL or Kiln STFT comparison.", cmd: "python3 adapters/python/tests/test_dsp_quality.py" },
          { id: "dl-web", repo: "dsp-lab", x: 1348, y: 550, w: 335, h: 255, title: "SAB Worklet, Rust cpal & Clasp Bench", tag: "dsp-rt cpal · web-demo · clasp-bench (:8788)", lines: ["Zero-GC WASM linear-memory scratch buffers", "Atomics lock-free oscilloscope (Analyser fallback)", "AudioParam descriptors, X/Y MPE pad & #patch URLs"], detail: "Full browser synthesizer workstation running on a dedicated real-time WebAudio worklet thread.", cmd: "node adapters/typescript/web-demo/serve.mjs" }
        ],
        edges: [
          { from: "dl-preset", to: "dl-osc", kind: "preset", label: "Unison & ModMatrix<8>" },
          { from: "dl-preset", to: "dl-filters", kind: "preset", label: "Cutoff, Q, FilterType" },
          { from: "dl-mpe", to: "dl-osc", kind: "symbolic", label: "Per-voice pitch/pressure" },
          { from: "dl-mpe", to: "dl-filters", kind: "symbolic", label: "MPE timbre ±2 octaves" },
          { from: "dl-ring", to: "dl-osc", kind: "bridge", label: "TripleBuffer params" },
          { from: "dl-osc", to: "dl-filters", kind: "audio", label: "Planar stereo voices" },
          { from: "dl-filters", to: "dl-phys-stft", kind: "audio", label: "DspNode Series / FxChain" },
          { from: "dl-phys-stft", to: "dl-ring", kind: "audio", label: "SPSC scope telemetry" },
          { from: "dl-osc", to: "dl-rtsan", kind: "evidence", label: "0-alloc & nonblocking" },
          { from: "dl-filters", to: "dl-rtsan", kind: "evidence", label: "WDF/ZDF RT verified" },
          { from: "dl-phys-stft", to: "dl-parity", kind: "audio", label: "C++20 vs Rust <1e-7" },
          { from: "dl-rtsan", to: "dl-parity", kind: "evidence", label: "CI gate passed" },
          { from: "dl-parity", to: "dl-juce", kind: "bridge", label: "cpp/core → AU/VST3/CLAP" },
          { from: "dl-parity", to: "dl-py", kind: "bridge", label: "extern C cdylib/dylib" },
          { from: "dl-parity", to: "dl-web", kind: "bridge", label: "dsp-wasm linear mem" },
          { from: "dl-ring", to: "dl-web", kind: "bridge", label: "SAB Atomics ringbuffer" },
          { from: "dl-mpe", to: "dl-web", kind: "symbolic", label: "WebMIDI & X/Y Pad" }
        ],
        journeys: [
          { id: "all", name: "All DSP-Lab Internal Flows (17 Wires)", nodes: [], edges: [] },
          { id: "dl-j1", name: "RT MPE Path · MPE Input → SIMD Unison → ZDF/WDF/STFT → Parity → SAB Worklet", nodes: ["dl-mpe", "dl-osc", "dl-filters", "dl-phys-stft", "dl-parity", "dl-web"], edges: [2, 5, 6, 10, 14] }
        ]
      }
    };

    // =========================================================================
    // 3. ATLAS CATALOG (52 ITEMS FOR TAB 3)
    // =========================================================================
    const ATLAS_ITEMS = [
      { repo: "aural", kind: "Provider Suite", name: "aural_build / inspect / validate", meta: "pocket.aural/v1 · SQLite", desc: "Builds immutable .aural SQLite editions (musical, signal, dj_prep profiles) pinned to complete-file SHA-256 and integer [start_frame, end_frame).", cmd: "pocket aural-build --spec '{\"audio_path\":\"in.wav\",\"output_path\":\"out.aural\",\"profile\":\"dj_prep\"}'" },
      { repo: "aural", kind: "Provider Suite", name: "aural_query / detail / contrast / render_audit", meta: "5-Band v2 + BS.1770-4 LUFS", desc: "Millisecond-indexed queries over signal.window, coverage unions, low-end dropouts, true-peak dBTP, and A/B passage spectral contrast.", cmd: "pocket aural-inspect --spec '{\"aural_path\":\"out.aural\"}'" },
      { repo: "aural", kind: "Provider Suite", name: "aural_live_capture / live_read / live_seal", meta: "f32le Stdin Stream Journal", desc: "Journals live f32le PCM streams with explicit x.pocket.live_gap dropout intervals and seals finished captures to verified WAV SHA-256.", cmd: "pocket aural-live-capture start --spec '{\"journal_dir\":\"./cap\",\"sample_rate\":48000,\"channels\":2}'" },
      { repo: "aural", kind: "Provider Suite", name: "aural_groove_feel & tempo_fold_autocorr", meta: "Rhythm & Bar-1 Parity", desc: "Measures four_on_floor_score, 1.4–9 kHz triplet_ratio, brightness_db, 0.75x/1.333x/5:8 metric aliasing folds, and step-0 kick lock.", cmd: "pocket aural-groove-feel --spec '{\"aural_path\":\"out.aural\"}'" },
      { repo: "aural", kind: "Provider Suite", name: "aural_enrich (jazz_v1) & compare_editions", meta: "Split-Register CQT/VQT", desc: "24-bin/oct Brown-Puckette CQT separating bass (36.7–130.8 Hz) from HPSS upper voicings across 144 jazz chord templates + bar-by-bar edition diffs.", cmd: "pocket aural-enrich --spec '{\"aural_path\":\"in.aural\",\"output_path\":\"jazz.aural\",\"harmony_profile\":\"jazz_v1\"}'" },
      { repo: "aural", kind: "Provider Suite", name: "aural_score_attach / export & Core Bridges", meta: "MIDI · ABC · MusicXML 4.0", desc: "Embeds polyphonic pocket.aural-score/v1 notation, timed passages, 4-band handoff audits, and bridges bidirectionally with Pocket store_root materials.", cmd: "pocket aural-score-export --spec '{\"aural_path\":\"scored.aural\",\"output_dir\":\"./exports\",\"formats\":[\"musicxml\",\"midi\"]}'" },

      { repo: "pocket", kind: "Provider Suite", name: "Peek (analyze_region)", meta: "pocket.track-map/v1 · <=600s", desc: "Zero-file read-only passage inspection: spectral-flux attacks, competing pulse grids, half/double tempo folds, 8s drift, circular band phase & 4s chroma.", cmd: "pocket peek ./sketch.wav --start 0 --duration 32" },
      { repo: "pocket", kind: "DAW & Plugin", name: "Thread (inspect_set / thread_region)", meta: "Ableton Live 12 .als Reader", desc: "Offline .als parser inventorying tracks, clips, warp markers, EQ8, and automation; maps arrangement beats ↔ inward integer source frames.", cmd: "pocket thread ./project.als" },
      { repo: "pocket", kind: "DAW & Plugin", name: "Stitch (create_trial / prepare_native_trial)", meta: "pocket.native-trial/v2", desc: "Cuts zero-fade DOUBLE-WAV comparison excerpts, logs frame-scoped listener notes, and prepares relocated Live 12 native trial projects + renders.", cmd: "pocket stitch create --spec @trial.json" },
      { repo: "pocket", kind: "DAW & Plugin", name: "Baste (observe_live / baste_build_device)", meta: "Baste.amxd · Read-Only LiveAPI", desc: "Momentary, strictly read-only snapshot of an open (even unsaved) Ableton Live 12 Suite session over bearer-authenticated loopback, freeing all LiveAPI handles.", cmd: "pocket baste-device --output ./Baste.amxd" },
      { repo: "pocket", kind: "DAW & Plugin", name: "Pipette (promote_trial / pipette_validate)", meta: "pocket.promotion/v1", desc: "Promotes an explicitly keep-attributed Stitch v2 trial + usable render into a fresh self-contained Ableton project with sealed XML readback lineage.", cmd: "pocket pipette promote --spec @promote.json --output ./promoted-project" },
      { repo: "pocket", kind: "Provider Suite", name: "Weave & Record Bag", meta: "pocket.set-plan-handle/v1", desc: "Sealed SHA-verified Record Bags (+ create_aural_record_bag) feeding Weave’s deterministic baseline and seeded creative set route planner.", cmd: "pocket weave plan --bag ./bag.json --brief peak_time" },
      { repo: "pocket", kind: "Provider Suite", name: "Whisker & Selection Workspace", meta: "hold · lift · left_turn Lanes", desc: "Live next-record candidates with groove-chapter clustering and CAS revision-checked shared human/agent session (zero inference/network in loop).", cmd: "pocket workspace --workspace-dir ./crate-session" },
      { repo: "pocket", kind: "DAW & Plugin", name: "Shuttle (Serato DJ Pro + DDJ-FLX4)", meta: "Hardware Takeover Revocation", desc: "Experimental macOS live crate bridge: APFS crate snapshot, OCR/48kHz observation, Whisker options, and instant physical FLX4 MIDI takeover revocation.", cmd: "pocket shuttle-observe --spec @shuttle.json" },
      { repo: "pocket", kind: "Provider Suite", name: "Harmony & Deterministic Reference Synth", meta: "winner_selected: false", desc: "Rational arrangement_qn chord progressions, 4 geometric voicing candidates, and pure-SciPy epiano_rhodes_trio_v1 float64 reference renders.", cmd: "pocket harmony-voicing-propose --spec @prog.json" },
      { repo: "pocket", kind: "Provider Suite", name: "MIDI Material, Structure, Lifecycle & MPE", meta: "pocket.material/v1 · SMF1", desc: "Enharmonic written_pitch spelling, motif relation DAGs, groove/timing alternatives, CC64 sustain lifecycle reservations, and per-note MPE channel plans.", cmd: "pocket midi-analyze --spec '{\"store_root\":\"./store\",\"material_id\":\"mat_1\"}'" },
      { repo: "pocket", kind: "Provider Suite", name: "Playable Sample Zones & Performance Recovery", meta: "Live 12.4.7 Drum Rack Package", desc: "Integer-frame sample zones, rational trigger patterns, optimistic-concurrency transforms, bit-exact playable_export, and recorded MIDI take extraction.", cmd: "pocket playable-export --spec @padkit.json" },
      { repo: "pocket", kind: "Web Studio", name: "Musical Context & Practice Review UI", meta: "pocket.practice-feedback/v2", desc: "Step-tempo clocks, multi-anchor context resolution, lossless PCM16 browser previews, and 127.0.0.1 UI for confirmed human listening reports.", cmd: "pocket practice-review --store-root ./store" },
      { repo: "pocket", kind: "Provider Suite", name: "Stems, Offline DSP, Set Builder & Embeddings", meta: "SAM Audio · libsoxr · CLAP 512-D", desc: "Zero-phase Butterworth Mid/Side EQ carver, isolated offline SAM Audio, 28-bit libsoxr/rubberband, 9-style offline .als Set Builder, and pinned local CLAP.", cmd: "pocket inspect-dsp-capabilities --spec '{}'" },

      { repo: "pocket-apps", kind: "Provider Suite", name: "Clasp Local Gateway (pocket clasp)", meta: "pocket.clasp/v1 · 127.0.0.1", desc: "Schema-validated loopback gateway serving /clasp/v1/client.mjs, CSRF/CSP guards, workspace path containment, HTTP 206 media streaming, and audit log.", cmd: "pocket clasp --workspace ./music --apps-dir ./pocket-apps/apps --port 0" },
      { repo: "pocket-apps", kind: "Web Studio", name: "aural-lens (AURAL Lens)", meta: "Official · Audio Evidence UI", desc: "Build, validate, seek, and diff .aural SQLite stores on a 190px 2D canvas plotting spectral energy, dropouts, rhythm ticks, and chord spans.", cmd: "pocket clasp --workspace ./music --app-dir aural-lens=./pocket-apps/apps/aural-lens" },
      { repo: "pocket-apps", kind: "Web Studio", name: "harmony-bench (Harmony & Voicing Bench)", meta: "Official · Piano Roll & A/B", desc: "Sketch rational-time progressions, compare all 4 deterministic voicings on a spelled piano-roll canvas, stream reference renders, and log human feedback.", cmd: "pocket clasp --workspace ./music --app-dir harmony-bench=./pocket-apps/apps/harmony-bench" },
      { repo: "pocket-apps", kind: "Web Studio", name: "stem-bench (Stem & DSP Workbench)", meta: "Official · 20Hz–20kHz EQ Canvas", desc: "3-tab non-destructive studio: zero-phase Butterworth + Mid/Side EQ carver, Catmull-Rom/libsoxr resample + Rubber Band warp, and local SAM Audio.", cmd: "pocket clasp --workspace ./music --app-dir stem-bench=./pocket-apps/apps/stem-bench" },
      { repo: "pocket-apps", kind: "Web Studio", name: "pad-kit (Sample Zone & Pad Slicer)", meta: "Official · Keys 1–8 + 16-Step", desc: "Slice integer [start_frame, end_frame) zones on a waveform canvas, play pads via Web Audio, sequence rational 16th steps, and export Drum Rack kits.", cmd: "pocket clasp --workspace ./music --app-dir pad-kit=./pocket-apps/apps/pad-kit" },
      { repo: "pocket-apps", kind: "Web Studio", name: "explorer (Contract Explorer)", meta: "Official · Draft 2020-12 Runner", desc: "Filter all installed Pocket providers, inspect live strict JSON schemas, run workspace-scoped test calls, copy ClaspClient snippets, and inspect audit logs.", cmd: "pocket clasp --workspace ./music --app-dir explorer=./pocket-apps/apps/explorer" },
      { repo: "pocket-apps", kind: "Web Studio", name: "audio-check (Audio Identity Checker)", meta: "Example · ~50-Line Starter", desc: "Minimal MIT starter micro-app demonstrating ClaspClient file discovery, identify_audio SHA-256 receipts, and byte-range HTML5 audio streaming.", cmd: "pocket clasp --workspace ./music --app-dir audio-check=./pocket-apps/apps/audio-check" },

      { repo: "amadeus", kind: "Rust Crate", name: "amadeus-core", meta: "SL₂(ℤ) · 224 Forte · Viterbi", desc: "15-module pure-Rust engine: 4-byte Pitch(fifths, octaves), PCSet/ToneRow, Rational Timeline, PS13s1 speller, Classical/Jazz harmony, Fux counterpoint, Scala/JI.", cmd: "cargo test -p amadeus-core" },
      { repo: "amadeus", kind: "Rust Crate", name: "amadeus-score", meta: "Hierarchical Notation DOM", desc: "Score → Part → Measure → Voice → ScoreItem DOM with lossless cross-barline TieKind splitting and exact bidirectional Timeline conversion.", cmd: "cargo test -p amadeus-score" },
      { repo: "amadeus", kind: "Rust Crate", name: "amadeus-io", meta: "MIDI · MPE · MusicXML · **kern", desc: "Pure-Rust WASM-safe codecs for SMF & Microtonal MPE MIDI (±0.35c), MusicXML round-trip, Humdrum **kern, DCML RomanText (.rntxt), LilyPond & WAV.", cmd: "amadeus analyze-file ./chorale.krn" },
      { repo: "amadeus", kind: "Synth Engine", name: "amadeus-audio", meta: "7 Patches + 4 Drum Grooves", desc: "Zero-asset polyphonic Chebyshev/FM studio synth (Rhodes, Piano, Bass, Sax, Muted Trumpet, Guitar, Vibes), room reverb, optional .sf2 & rodio.", cmd: "amadeus play-prog \"Dm9 G13 Cmaj9\" --groove swing" },
      { repo: "amadeus", kind: "Synth Engine", name: "amadeus-worklet", meta: "Zero-Alloc C-ABI AudioWorklet", desc: "16-voice Rust→WASM real-time browser AudioWorklet supporting exact microtonal note_on_hz over MessagePort with zero COOP/COEP header requirement.", cmd: "cargo build --target wasm32-unknown-unknown -p amadeus-worklet --release" },
      { repo: "amadeus", kind: "DAW & Plugin", name: "amadeus-plug", meta: "nih-plug CLAP + VST3 MIDI-FX", desc: "Real-time DAW MIDI-FX plugin: Diatonic Triad, Evans Rootless Jazz 7th, Neo-Riemannian P/L/R, and Microtonal MPE (12-TET, 5-Limit JI, Meantone, 19/31-EDO).", cmd: "cargo build --manifest-path crates/amadeus-plug/Cargo.toml --release" },
      { repo: "amadeus", kind: "Provider Suite", name: "amadeus-cli", meta: "14 CLI Subcommands", desc: "Command-line theory Swiss army knife: chord, play, play-prog, voice-lead, fret, find-key, analyze-prog, analyze-file, tonnetz, figured-bass, pc-set, tone-row, spell.", cmd: "amadeus figured-bass \"C2:6 F2:4/2 G2:7 C2\"" },
      { repo: "amadeus", kind: "Rust Crate", name: "amadeus-py (amadeus-music)", meta: "PyO3 abi3-py311 Wheel", desc: "Frozen Python Pitch, Interval, Chord, Scale, Key & Voicing classes with + / - group operators, .play(), and 23 counterpoint/tuning/corpus functions.", cmd: "python3 -c \"import amadeus; print(amadeus.Pitch('F#4') + amadeus.Interval('P5'))\"" },
      { repo: "amadeus", kind: "Web Studio", name: "amadeus-wasm & @rpalermodrums/amadeus", meta: "TypeScript SDK + 2 Web Studios", desc: "Full WASM theory, MPE, MusicXML/**kern & stereo PCM synth bindings powering demo/index.html and demo/lab.html.", cmd: "wasm-pack build crates/amadeus-wasm --target web" },

      { repo: "barry", kind: "Rust Crate", name: "barry-core", meta: "25 Modules · Exhaustive Proofs", desc: "3-Parent genesis, 48-vertex Q₄ Diminished Hypercube, Bipolar Monk X-Ray, 4 6th-Dim scales, borrowing, Movement DSL, Bebop Parity, PCFG, Weimar MLUs & Dual-Lens.", cmd: "cargo test -p barry-core" },
      { repo: "barry", kind: "DAW & Plugin", name: "barry-plug", meta: "nih-plug CLAP + VST3 Harmonizer", desc: "Live DAW MIDI-FX plugin: Drop-2 6th-Dim Harmonizer (with automatic passing Dim7), 1/2-Note Borrow, 5-Horn Supersax Block, and Half-Step Scale Snap.", cmd: "cargo build --manifest-path crates/barry-plug/Cargo.toml --release" },
      { repo: "barry", kind: "Provider Suite", name: "barry-cli", meta: "23 Jazz CLI Subcommands", desc: "cycle, fret-cycle, contrary, under-melody, borrow, descend, line, reharm, xray, monk, lattice, solo, jam, rosetta, compare, weimar, grammar, irealb:// & .ls.", cmd: "barry lattice G7" },
      { repo: "barry", kind: "Rust Crate", name: "barry-py (barry-harmony)", meta: "Single-Import Superset Wheel", desc: "Compiles amadeus-py + 28 Barry Harris harmonic, melodic, Weimar, PCFG, chart-interop, and audio functions into one zero-downcast-friction Python wheel.", cmd: "python3 -c \"import barry; print(barry.explain_any_voicing(['C4','E4','F#4','A#4']))\"" },
      { repo: "barry", kind: "Web Studio", name: "Monk Studio, Rosetta Stone & Story Guide", meta: "demo/index · rosetta · story", desc: "Interactive Q₄ & Bipolar Monk X-Ray explorer, 14-mode Berklee/Classical-to-Barry Rosetta translator, and 11-chapter interactive jazz listening guide.", cmd: "npx serve packages/barry-ts/demo" },
      { repo: "barry", kind: "Web Studio", name: "Dual-Lens Studio (dual-lens.html)", meta: "Amadeus vs. Barry Per-Bar Diff", desc: "Runs conventional Roman/Berklee/PLR analysis head-to-head against Barry 6th-Dim & ii→V collapse across MIDI, MusicXML, or 6 cross-genre benchmarks.", cmd: "barry compare --benchmark chopin-em" },
      { repo: "barry", kind: "Web Studio", name: "Endless Jazz Radio & Live Trading-4s Coach", meta: "10-Ch Web MIDI + @strudel/core", desc: "Continuous 6-style comping + 7-mode soloist radio, MPC 8-pad sampler chops, Strudel live-coding bridge, and reactive Web MIDI Trading-4s improvisation coach.", cmd: "barry jam \"Cm7 | Fm7 | Dm7b5 G7alt | Cm6\" --choruses 4" },

      { repo: "kiln", kind: "Synth Engine", name: "kiln :: foley_morph", meta: "Challenge 01 · 3-Stage Modal", desc: "Antique clockwork/wood ticks & rain-on-glass exciters driving a seamless kalimba → glass harp → cathedral modal bank into a warm tape chord cloud.", cmd: "kiln render foley_morph --out ./renders/foley_morph --no-serum2" },
      { repo: "kiln", kind: "Synth Engine", name: "kiln :: hand_drums", meta: "Challenge 02 · Helmholtz Modal", desc: "Physical hand-drum percussion: Djembe Bass with 4 ms delayed 78 Hz Helmholtz goblet boom, Tone, Muted Palm, Conga Open & <5 ms whip-crack Conga Slap.", cmd: "kiln render hand_drums --out ./renders/hand_drums" },
      { repo: "kiln", kind: "Synth Engine", name: "kiln :: velocity_rhodes", meta: "Challenge 03 · Tine Excursion", desc: "Single unified patch where velocity morphs 18 ms wool-felt whisper (pp) → 7:1 suitcase bell (mf) → asymmetric Fender Twin attack bark (ff) + damper bus.", cmd: "kiln render velocity_rhodes --out ./renders/velocity_rhodes" },
      { repo: "kiln", kind: "Synth Engine", name: "kiln :: vocal_pad", meta: "Challenge 04 · Vowel Formants", desc: "Band-limited glottal pulse + pre-formant breath noise exciting parallel animated F1/F2/F3 filters (“ahh” → “ohh” → “uhh”) with choir stagger & pitch sigh.", cmd: "kiln render vocal_pad --out ./renders/vocal_pad" },
      { repo: "kiln", kind: "Synth Engine", name: "kiln :: techno_kick", meta: "5 Phase-Locked Club Archetypes", desc: "Berghain F1 rumble, Detroit 909 G1 sub, Industrial D#1 split-band fuzz, Hypnotic Dub E1, and Modular FM F#1 bassline with >=0.99 sub-120 Hz mono phase lock.", cmd: "kiln render techno_kick --out ./renders/techno_kick" },
      { repo: "kiln", kind: "DAW & Plugin", name: "kiln.hosts.vital & kiln.hosts.serum2", meta: "Vital 1.5.5 JSON + Serum 2 VST3", desc: "Zero-dep MIT Vital 1.5.5 .vital JSON generator/validator (quartic envelope scaling + Formant model 5.0) and optional pedalboard Serum 2 VST3 renderer.", cmd: "kiln export-vital sighing_vocal_pad --out ./sighing_vocal_pad.vital" },
      { repo: "kiln", kind: "Provider Suite", name: "kiln.eval & kiln.listening_room", meta: "Multi-Res STFT + Studio HTML", desc: "Pure-SciPy AudioReport (attack_ms, harmonicity, 5-band dB, mono_correlation, velocity expressiveness, Multi-Res STFT loss) + zero-CORS dark HTML room.", cmd: "kiln eval ./renders/vocal_pad/01_vowel_morph_ahh_ohh_uhh.wav" },

      { repo: "dsp-lab", kind: "Rust Crate", name: "cpp/core & rust/dsp-core", meta: "<1e-7 Parity · 0 Heap Allocs", desc: "Twin zero-dep C++20 (SimdFloat4 NEON/SSE2, [[clang::nonblocking]] RTSan) & Rust (rt_no_alloc, DspNode/Series/FxChain, SpscRingBuffer, TripleBuffer) cores.", cmd: "(cd rust && cargo test)" },
      { repo: "dsp-lab", kind: "Synth Engine", name: "PolySynth + Unison + ZDF Ladder + WDF", meta: "MPE Per-Note Expression", desc: "1–7 voice PolyBLEP unison, release-first voice stealing, FixedModMatrix<8>, 12dB TptSvf, 24dB ZDF Moog Ladder, 2x/4x Oversampler & WdfDiodeClipper.", cmd: "./build/cpp/cli/dsp_render_cli demo_chord.wav" },
      { repo: "dsp-lab", kind: "Synth Engine", name: "KarplusStrongString & StftProcessor", meta: "Physical & Zero-Alloc Spectral", desc: "Pre-allocated fractional-delay plucked-string waveguide plus zero-allocation overlap-add STFT processor supporting Spectral Gate, Freeze, and Robotize.", cmd: "./build/cpp/cli/dsp_offline_compare" },
      { repo: "dsp-lab", kind: "DAW & Plugin", name: "cpp/plugin (JUCE 8) & cpp/engine (CoreAudio)", meta: "AU · VST3 · CLAP · Standalone", desc: "Native macOS CoreAudio standalone engine plus JUCE 8 polyphonic synthesizer plugin exporting AudioUnit, VST3, Standalone, and optional CLAP binaries.", cmd: "cmake -B build-plugin -G Ninja -DDSP_LAB_BUILD_PLUGIN=ON -DDSP_LAB_ENABLE_CLAP=ON" },
      { repo: "dsp-lab", kind: "Provider Suite", name: "adapters/python & dsplab.preset/v1", meta: "Rust vs. C++ Parity Harness", desc: "Zero-dep ctypes RenderEngine (timed MIDI + automation), ProcessorChain, O(1) StreamingWavWriter, and 4 cross-target factory JSON presets.", cmd: "python3 adapters/python/tests/test_dsp_quality.py" },
      { repo: "dsp-lab", kind: "Web Studio", name: "SAB AudioWorklet + WebMIDI + X/Y Studio", meta: "Lock-Free Atomics Oscilloscope", desc: "Zero-GC Rust WASM AudioWorklet streaming telemetry via SharedArrayBuffer Atomics to a 60fps scope with WebMIDI MPE, X/Y expressive pad & #patch sharing.", cmd: "node adapters/typescript/web-demo/serve.mjs" },
      { repo: "pocket", kind: "Provider Suite", name: "Chalk (separate / transcribe / export / promote)", meta: "VQT + BasicPitch ONNX + AURAL Reconcile", desc: "Separates, transcribes (monophonic, 36-bin/oct VQT iter_harm_sub_v1, multiband drums, tonal_focus, horns_focus), AURAL-reconciles, and engraves SMF/ABC/MusicXML scores.", cmd: "pocket chalk-transcribe --spec @chalk.json" },
      { repo: "pocket", kind: "Provider Suite", name: "ALS Integrity, 5-Axis Render Audit, Zoom-Out & Crate Gates", meta: "19 Adoption Capabilities · Live 12 & AURAL", desc: "validate_als_integrity, set_render_audit, audit_complex_set_execution, build_portal_speed_invariant_warps, multi-scale tonal/downbeat zoom-out, drift warps & crate hygiene.", cmd: "pocket set-render-audit --spec '{\"build_dir\":\"./build\",\"audition_dir\":\"./audition\"}'" },
      { repo: "pocket-apps", kind: "Web Studio", name: "jazz-ear (Jazz Ear Studio)", meta: "Official · 8-Module Ear Training & SM-2", desc: "Progressive 8-module jazz ear-training roadmap with SM-2 spaced repetition, 40-skill 6th-diminished & functional drill catalog, Grand Staff SVG, and Clasp synthesis.", cmd: "pocket clasp --workspace ./music --app-dir jazz-ear=./pocket-apps/apps/jazz-ear" },
      { repo: "pocket-apps", kind: "Web Studio", name: "set-audit (Set Audit & Seam Workbench)", meta: "Official · 5-Axis Post-Render Triage", desc: "Rhythm-profile-aware 5-axis DJ set audit UI (set_render_audit + check_seam_energy) with 16-step kick/hat polar plots, synced seam audition, and reviewable trim JSON.", cmd: "pocket clasp --workspace ./music --app-dir set-audit=./pocket-apps/apps/set-audit" },
      { repo: "amadeus", kind: "Rust Crate", name: "amadeus-pad (Isomorphic Scale Grid & Trackpad FFI)", meta: "Pure-Rust Grid · Voice-Led Chords · C FFI", desc: "Isomorphic scale grid, trackpad chord/expression controller engine, and zero-alloc C FFI header bridging algebraic pitch lattices to native touch surfaces.", cmd: "cargo test -p amadeus-pad" },
      { repo: "amadeus", kind: "Rust Crate", name: "amadeus-xenharmonic", meta: "u128 5..128-EDO · MOS & CPS", desc: "Erv Wilson Moment-of-Symmetry (MOS) scales, Combination Product Sets (Hexany/Eikosany), and rank-2 Regular Temperaments with exact comma-vanishing proofs.", cmd: "cargo test -p amadeus-xenharmonic" },
      { repo: "amadeus", kind: "Provider Suite", name: "amadeus-mcp (10 Deterministic MCP Tools)", meta: "JSON-RPC 2.0 (2024-11-05) · stdio & WASM", desc: "Zero-hallucination MCP server exposing Florid counterpoint verification, figured bass, PS13s1+VoSA, Spiral/Tonnetz, GTTM reduction, MOS/EDO, Forte & MIDI 2.0/MTS.", cmd: "cargo run --release -p amadeus-mcp" },
      { repo: "amadeus", kind: "Rust Crate", name: "amadeus-ml (WAV-to-Score Sidecar)", meta: "Weight-Free CQT + Klapuri (ADR-010)", desc: "Out-of-core polyphonic WAV/PCM transcriber (CQT + 2nd..6th overtone peeling + ExternalSidecarFrameSpec) piping into PS13s1 → VoSA → MusicXML 4.0 & ABC 2.1.", cmd: "cargo test -p amadeus-ml" },
      { repo: "amadeus", kind: "Rust Crate", name: "amadeus-corpus & MIDI 2.0 / JamWirePacket", meta: "32-Work 4-Century Corpus + Fuzz", desc: "Built-in 32-work corpus (1550–1975 across 4 eras), <64B WebRTC JamWirePacket codec, Native MIDI 2.0 UMP (.midi2), ABC 2.1, MEI 5.0 & 8 proptest fuzz suites.", cmd: "cargo test -p amadeus-corpus" },
      { repo: "barry", kind: "Provider Suite", name: "barry-mcp (10 Jazz Agent MCP Tools)", meta: "JSON-RPC 2.0 · stdio / CLI / WASM", desc: "Exposes 10 deterministic Barry Harris & jazz tools (including barry_xray_voicing, barry_transcribe_wav_xray, and export_jam_room_musicxml) alongside 3 resources.", cmd: "cargo run --release --bin barry-mcp" },
      { repo: "barry", kind: "Rust Crate", name: "barry-ml (Hard-Masked Markov Sidecar)", meta: "<32 KB · guard_verified: true · :9124", desc: "ConstrainedMarkovSidecar hard-masked at every step by barry-core’s 6th-Dim lattice + validate_sidecar_output and zero-dep HTTP server on 127.0.0.1:9124.", cmd: "cargo run --release --bin barry-ml-sidecar" },
      { repo: "barry", kind: "Web Studio", name: "WebRTC Jam Room (jam.html) & desktop-tauri", meta: "12th PWA Studio · <2 KB/s MIDI 2.0 · <15 MB", desc: "4-seat collaborative Trading-4s mesh over RTCDataChannel/BroadcastChannel + virtual bandmates, Group MusicXML 4.0 export, and Tauri v2 Desktop/iPad companion.", cmd: "node tools/jam-signaling-relay.mjs" },
      { repo: "barry", kind: "Web Studio", name: "Dual-Geometry (geometry.html) & 4-Century Monograph", meta: "3D Spiral ↔ 4D Q₄ · 32 Works", desc: "Animated 3D Chew Spiral Array synced with rotatable 4D Q₄ Hypercube, CQT Mic Voicing X-Ray, GTTM reduction & 32-work Theory of Theories empirical monograph.", cmd: "cargo run -p barry-cli -- monograph --format markdown" },
      { repo: "barry", kind: "Provider Suite", name: "@barry-jazz/strudel", meta: "Official Strudel Combinators (6/6 Tests)", desc: "Publishable ESM + TypeScript live-coding combinators (barry6dim, borrow, supersax, tonnetzWalk, movementPattern, registerBarryCombinators).", cmd: "node packages/barry-strudel/test/smoke.mjs" },
      { repo: "kiln", kind: "Synth Engine", name: "kiln :: plucked_strings & bowed_strings", meta: "Challenges 06–07 · Waveguide & Rosin", desc: "Dual-polarization fractional-delay waveguide (Upright Bass, Kora, Nylon Guitar) and Helmholtz stick-slip rosin cello/viola/violin with Strings-to-Vox formants.", cmd: "kiln play plucked_strings --midi ./bass.mid --out ./bass.wav" },
      { repo: "kiln", kind: "Synth Engine", name: "kiln :: brass_swell & metallophone", meta: "Challenges 08–09 · Lip-Reed & Ombak", desc: "Nonlinear lip-reed cuivré Flugelhorn / Cup / Miles Harmon Mute horns plus arch-undercut Soul-Jazz Vibraphone and Balinese bronze gamelan ombak.", cmd: "kiln render brass_swell --out ./renders/brass_swell" },
      { repo: "kiln", kind: "Synth Engine", name: "kiln :: microsound_field, acoustic_drums & compose", meta: "Challenges 10–11 + 5-Stem Mix Critic", desc: "Poisson droplet/wind waveguides, 20-wire coiled snare & Chladni B20 bronze breakbeat kit, and 5-stem Jazz-Hop ensemble composer auditing <120Hz phase & mud.", cmd: "kiln compose midnight_blue_pocket --out ./renders/ensemble --room" },
      { repo: "kiln", kind: "Provider Suite", name: "kiln.opt (CMA-ES Match) & kiln.translate", meta: "SynPlant-Style [0,1]ᴰ · Vital ↔ Serum 2", desc: "Pure-NumPy Latin-Hypercube + CMA-ES target-WAV patch matcher and bidirectional PatchSpec ↔ custom-wavetable Vital 1.5.5 ↔ Serum 2 translator.", cmd: "kiln match brass_swell --target ./horn.wav --out ./matched" },
      { repo: "kiln", kind: "DAW & Plugin", name: "KilnSynth.clap/.vst3, AudioWorklet, .sfz & kiln-mcp", meta: "Zero-Dep Rust CLAP 1.2.2 / VST3 3.7 · 11 MCP", desc: "16-voice native Rust DAW plugins (kiln build-plugin), <3ms 48kHz browser AudioWorklet (kiln serve), multi-vel×RR .sfz v2 baker (kiln bake) & 11-tool kiln mcp.", cmd: "kiln build-plugin --out ./renders/plugins" },
      { repo: "dsp-lab", kind: "Synth Engine", name: "8×8 FDN Stereo FX, SampleZoneEngine & cpal RT", meta: "Wave 4 · FdnReverb8 · 16 Choke Zones", desc: "2-in/2-out Chorus/Phaser/LookaheadLimiter + 8×8 Householder FDN reverb, 16-zone Hermite sampler with choke groups, anti-click CC64/panic/seek & Rust cpal RT host.", cmd: "./rust/target/release/dsp-rt --self-test" },
      { repo: "dsp-lab", kind: "Provider Suite", name: "Kaiser Sinc/PVoc, BS.1770-4, Gates E3–E9 & Clasp", meta: "Waves 5–7 · Dual-Clock Transport · :8788", desc: "28-bit Kaiser sinc resampler, transient phase vocoder, BS.1770-4/dBTP AURAL kernel, dsplab_reference/v1, Gates E3–E7/E9 XRUN takeover & Clasp Audition Workbench.", cmd: "PYTHONPATH=adapters/python python3 -m dsplab_py.clasp_gateway --port 8788" }
    ];

    // =========================================================================
    // 4. WEB AUDIO STUDIO ENGINE
    // =========================================================================
    let audioCtx = null, masterGain = null, analyser = null;
    let audioEnabled = true, masterVol = 0.65;

    function ensureAudio() {
      if (!audioEnabled) return null;
      if (!audioCtx) {
        const AC = window.AudioContext || window.webkitAudioContext;
        if (!AC) return null;
        audioCtx = new AC();
        masterGain = audioCtx.createGain();
        masterGain.gain.value = masterVol * 0.55;
        analyser = audioCtx.createAnalyser();
        analyser.fftSize = 1024;
        analyser.smoothingTimeConstant = 0.78;
        masterGain.connect(analyser);
        analyser.connect(audioCtx.destination);
      }
      if (audioCtx.state === "suspended") audioCtx.resume();
      return audioCtx;
    }

    function midiToHz(m) { return 440 * Math.pow(2, (m - 69) / 12); }

    function makeDriveCurve(amount) {
      const n = 256, curve = new Float32Array(n), k = 1 + amount * 14;
      for (let i = 0; i < n; i++) {
        const x = (i * 2) / (n - 1) - 1;
        curve[i] = Math.tanh(k * x + 0.18 * amount * x * x) / Math.tanh(k);
      }
      return curve;
    }

    function playRhodesNote(freq, startOffset = 0, dur = 1.0, vel = 0.56, bark = 0.25) {
      const ctx = ensureAudio();
      if (!ctx) return;
      const t0 = ctx.currentTime + startOffset;
      const carrier = ctx.createOscillator(), mod = ctx.createOscillator();
      const modGain = ctx.createGain(), shaper = ctx.createWaveShaper(), env = ctx.createGain();
      carrier.type = "sine";
      carrier.frequency.setValueAtTime(freq, t0);
      mod.type = "sine";
      mod.frequency.setValueAtTime(freq * (vel > 0.72 ? 7 : 2), t0);
      modGain.gain.setValueAtTime(freq * (0.4 + vel * 2.6), t0);
      modGain.gain.exponentialRampToValueAtTime(Math.max(4, freq * 0.12), t0 + 0.22);
      shaper.curve = makeDriveCurve(bark * vel);
      const attack = Math.max(0.002, 0.016 - vel * 0.013);
      env.gain.setValueAtTime(0.0001, t0);
      env.gain.linearRampToValueAtTime(0.2 * vel, t0 + attack);
      env.gain.exponentialRampToValueAtTime(0.0008, t0 + dur);
      mod.connect(modGain); modGain.connect(carrier.frequency);
      carrier.connect(shaper); shaper.connect(env); env.connect(masterGain);
      mod.start(t0); carrier.start(t0);
      mod.stop(t0 + dur + 0.03); carrier.stop(t0 + dur + 0.03);
    }

    function playRepoMotif(repo) {
      if (repo === "aural") {
        playRhodesNote(110, 0, 0.65, 0.6, 0.1);
        [523.25, 659.25, 783.99, 1046.5].forEach((f, i) => playRhodesNote(f, i * 0.05, 0.5, 0.42, 0.05));
      } else if (repo === "pocket") {
        [51, 58, 62, 65, 69].forEach((m, i) => playRhodesNote(midiToHz(m), i * 0.018, 0.85, 0.55, 0.32));
      } else if (repo === "pocket-apps") {
        [60, 67, 74].forEach((m, i) => playRhodesNote(midiToHz(m), i * 0.075, 0.65, 0.5, 0.15));
      } else if (repo === "amadeus") {
        [261.63, 327.04, 392.44, 523.25].forEach((f, i) => playRhodesNote(f, i * 0.04, 0.95, 0.48, 0.05));
      } else if (repo === "barry") {
        [48, 57, 60, 64].forEach(m => playRhodesNote(midiToHz(m), 0, 0.34, 0.5, 0.25));
        [50, 56, 59, 65].forEach(m => playRhodesNote(midiToHz(m), 0.22, 0.32, 0.46, 0.25));
        [52, 60, 64, 69].forEach(m => playRhodesNote(midiToHz(m), 0.44, 0.85, 0.58, 0.28));
      } else if (repo === "kiln") {
        [293.66, 440.0, 554.37, 659.25].forEach((f, i) => playRhodesNote(f, i * 0.05, 0.85, 0.52, 0.2));
      } else if (repo === "dsp-lab") {
        [48, 55, 62, 67, 71].forEach((m, i) => playRhodesNote(midiToHz(m), i * 0.03, 0.9, 0.54, 0.4));
      } else {
        playRhodesNote(440, 0, 0.4, 0.42, 0.1);
      }
    }

    function announce(msg) {
      const el = document.getElementById("live-announcer");
      if (el) el.textContent = msg;
    }

    async function copyCommand(cmd, btnEl) {
      try {
        await navigator.clipboard.writeText(cmd);
        const orig = btnEl.textContent;
        btnEl.textContent = "Copied ✓";
        announce(`Copied command: ${cmd}`);
        setTimeout(() => { btnEl.textContent = orig; }, 1500);
      } catch (_) {
        announce("Clipboard copy unavailable.");
      }
    }

    // =========================================================================
    // 5. INFINITE PAN/ZOOM/DRILL-DOWN ARCHITECTURE CANVAS ENGINE
    // =========================================================================
    const prefersReducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const darkMedia = window.matchMedia("(prefers-color-scheme: dark)");

    const canvasState = {
      graphId: "ecosystem",
      tx: 20,
      ty: 20,
      scale: 0.72,
      selectedNodeId: "pocket-core-node",
      selectedEdgeIdx: null,
      wireFilter: "all",
      journeyId: "all",
      pulsesOn: !prefersReducedMotion,
      minimapVisible: true,
      inspectorOpen: true,
      isFullscreen: false,
      dragging: false,
      dragStartX: 0,
      dragStartY: 0,
      dragOriginTx: 0,
      dragOriginTy: 0
    };

    const SVG_NS = "http://www.w3.org/2000/svg";
    function svgEl(tag, attrs = {}) {
      const el = document.createElementNS(SVG_NS, tag);
      for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
      return el;
    }

    function computeEdgeGeometry(n1, n2) {
      const c1x = n1.x + n1.w / 2, c1y = n1.y + n1.h / 2;
      const c2x = n2.x + n2.w / 2, c2y = n2.y + n2.h / 2;
      const dx = c2x - c1x, dy = c2y - c1y;

      let x1, y1, x2, y2, d;
      if (Math.abs(dx) > Math.abs(dy) * 0.95) {
        const right = dx >= 0;
        x1 = right ? n1.x + n1.w : n1.x;
        y1 = c1y + Math.max(-n1.h * 0.28, Math.min(n1.h * 0.28, dy * 0.15));
        x2 = right ? n2.x : n2.x + n2.w;
        y2 = c2y - Math.max(-n2.h * 0.28, Math.min(n2.h * 0.28, dy * 0.15));
        const bend = Math.max(48, Math.abs(x2 - x1) * 0.45);
        const cx1 = right ? x1 + bend : x1 - bend;
        const cx2 = right ? x2 - bend : x2 + bend;
        d = `M ${x1} ${y1} C ${cx1} ${y1}, ${cx2} ${y2}, ${x2} ${y2}`;
        return { d, mx: (x1 + cx1 + cx2 + x2) / 4, my: (y1 + y2) / 2 };
      } else {
        const down = dy >= 0;
        x1 = c1x + Math.max(-n1.w * 0.28, Math.min(n1.w * 0.28, dx * 0.15));
        y1 = down ? n1.y + n1.h : n1.y;
        x2 = c2x - Math.max(-n2.w * 0.28, Math.min(n2.w * 0.28, dx * 0.15));
        y2 = down ? n2.y : n2.y + n2.h;
        const bend = Math.max(44, Math.abs(y2 - y1) * 0.45);
        const cy1 = down ? y1 + bend : y1 - bend;
        const cy2 = down ? y2 - bend : y2 + bend;
        d = `M ${x1} ${y1} C ${x1} ${cy1}, ${x2} ${cy2}, ${x2} ${y2}`;
        return { d, mx: (x1 + x2) / 2, my: (y1 + cy1 + cy2 + y2) / 4 };
      }
    }

    let activePackets = [];
    let renderedNodesKey = "";

    function renderActiveGraph(fitAfter = false) {
      const g = GRAPHS[canvasState.graphId];
      if (!g) return;

      document.querySelectorAll(".graph-pill").forEach(btn => {
        const active = btn.dataset.graph === canvasState.graphId;
        btn.classList.toggle("is-selected", active);
      });

      document.getElementById("btn-back-master").hidden = canvasState.graphId === "ecosystem";
      document.getElementById("graph-overlay-title").textContent = g.title;
      document.getElementById("graph-overlay-sub").textContent = g.subtitle;
      document.getElementById("minimap-stats").textContent = `${g.nodes.length}N · ${g.edges.length}E`;

      const jSel = document.getElementById("journey-select");
      jSel.innerHTML = g.journeys.map(j => `<option value="${j.id}">${j.name}</option>`).join("");
      if (!g.journeys.some(j => j.id === canvasState.journeyId)) {
        canvasState.journeyId = "all";
      }
      jSel.value = canvasState.journeyId;

      const zonesGroup = document.getElementById("world-zones");
      const edgesGroup = document.getElementById("world-edges");
      const packetsGroup = document.getElementById("world-packets");
      const nodesGroup = document.getElementById("world-nodes");
      edgesGroup.innerHTML = "";
      packetsGroup.innerHTML = "";
      activePackets = [];

      const isLight = !darkMedia.matches;
      const cardFill = isLight ? "#fbf9f4" : "#142736";
      const textMain = isLight ? "#132f45" : "#f5f1e8";
      const textMuted = isLight ? "#446174" : "#a9bac6";
      const labelBg = isLight ? "#f5f1e8" : "#10222f";
      const nextNodesKey = `${canvasState.graphId}:${isLight ? "L" : "D"}`;
      const reuseNodes = renderedNodesKey === nextNodesKey && nodesGroup.children.length === g.nodes.length;

      if (!reuseNodes) {
        zonesGroup.innerHTML = "";
        nodesGroup.innerHTML = "";
        g.zones.forEach(z => {
          const zg = svgEl("g");
          zg.appendChild(svgEl("rect", {
            x: z.x, y: z.y, width: z.w, height: z.h, rx: 18,
            fill: z.color, "fill-opacity": isLight ? "0.05" : "0.06",
            stroke: z.color, "stroke-opacity": "0.3", "stroke-width": "1.6", "stroke-dasharray": "6 5"
          }));
          const lbl = svgEl("text", {
            x: z.x + 18, y: z.y + 24,
            fill: textMain, "fill-opacity": "0.75",
            "font-size": "11.5", "font-weight": "800", "letter-spacing": "0.06em"
          });
          lbl.textContent = z.label;
          zg.appendChild(lbl);
          zonesGroup.appendChild(zg);
        });
      }

      const nodeMap = Object.fromEntries(g.nodes.map(n => [n.id, n]));
      const activeJourney = g.journeys.find(j => j.id === canvasState.journeyId) || g.journeys[0];

      const hasJourney = activeJourney && activeJourney.id !== "all";
      const connectedEdgesOfSelected = new Set();
      const connectedNodesOfSelected = new Set();
      if (canvasState.selectedNodeId) {
        connectedNodesOfSelected.add(canvasState.selectedNodeId);
        g.edges.forEach((e, idx) => {
          if (e.from === canvasState.selectedNodeId || e.to === canvasState.selectedNodeId) {
            connectedEdgesOfSelected.add(idx);
            connectedNodesOfSelected.add(e.from);
            connectedNodesOfSelected.add(e.to);
          }
        });
      }

      g.edges.forEach((e, idx) => {
        const n1 = nodeMap[e.from], n2 = nodeMap[e.to];
        if (!n1 || !n2) return;
        const geom = computeEdgeGeometry(n1, n2);
        const wColor = (WIRE_COLOR[e.kind] || WIRE_COLOR.bridge).hex;

        const wireMatchesFilter = canvasState.wireFilter === "all" || canvasState.wireFilter === e.kind;
        const inJourney = !hasJourney || activeJourney.edges.includes(idx);
        const isEdgeSelected = canvasState.selectedEdgeIdx === idx;
        const touchesSelectedNode = canvasState.selectedNodeId ? connectedEdgesOfSelected.has(idx) : true;

        const prominent = wireMatchesFilter && (isEdgeSelected || (hasJourney ? inJourney : touchesSelectedNode));
        const opacity = !wireMatchesFilter ? 0.08 : (prominent ? 0.94 : 0.22);

        const eg = svgEl("g", { class: "eco-svg-clickable", "data-edge-idx": idx });
        eg.appendChild(svgEl("path", { d: geom.d, fill: "none", stroke: "transparent", "stroke-width": "16" }));

        const pathEl = svgEl("path", {
          d: geom.d,
          fill: "none",
          stroke: wColor,
          "stroke-opacity": opacity,
          "stroke-width": isEdgeSelected ? "3.8" : (prominent ? "2.6" : "1.6"),
          "marker-end": `url(#arrow-${e.kind})`
        });
        eg.appendChild(pathEl);

        if (e.label && (prominent || canvasState.wireFilter === e.kind)) {
          const pillW = Math.min(182, Math.max(76, e.label.length * 6.3 + 16));
          eg.appendChild(svgEl("rect", {
            x: geom.mx - pillW / 2, y: geom.my - 10, width: pillW, height: 19, rx: 6,
            fill: labelBg, "fill-opacity": "0.94",
            stroke: wColor, "stroke-opacity": prominent ? "0.75" : "0.3", "stroke-width": "1.1"
          }));
          const et = svgEl("text", {
            x: geom.mx, y: geom.my + 3, "text-anchor": "middle",
            fill: textMain, "fill-opacity": prominent ? "0.95" : "0.58",
            "font-size": "10", "font-family": "ui-monospace, monospace", "font-weight": "600"
          });
          et.textContent = e.label;
          eg.appendChild(et);
        }

        eg.addEventListener("click", (ev) => {
          ev.stopPropagation();
          canvasState.selectedEdgeIdx = idx;
          canvasState.selectedNodeId = null;
          playRhodesNote(523.25, 0, 0.35, 0.4, 0.1);
          renderActiveGraph(false);
          renderInspector();
        });

        edgesGroup.appendChild(eg);

        if (prominent) {
          const dot = svgEl("circle", {
            r: isEdgeSelected || hasJourney ? "4.6" : "3.4",
            fill: wColor,
            stroke: cardFill,
            "stroke-width": "1.2",
            opacity: canvasState.pulsesOn ? "0.95" : "0"
          });
          packetsGroup.appendChild(dot);
          activePackets.push({ pathEl, dot, offset: (idx * 0.19) % 1, speed: hasJourney ? 0.0048 : 0.0032 });
        }
      });

      if (reuseNodes) {
        Array.from(nodesGroup.children).forEach((ng) => {
          const nid = ng.getAttribute("data-node-id");
          const isSelected = canvasState.selectedNodeId === nid;
          const inJourney = !hasJourney || activeJourney.nodes.includes(nid);
          const isNeighbor = !canvasState.selectedNodeId || connectedNodesOfSelected.has(nid);
          const dim = (hasJourney && !inJourney) || (!hasJourney && canvasState.selectedNodeId && !isNeighbor);
          ng.setAttribute("opacity", dim ? "0.34" : "1");
          const glow = ng.querySelector(".eco-node-glow");
          if (glow) glow.setAttribute("stroke-opacity", isSelected ? "0.55" : "0");
          const body = ng.querySelector(".eco-node-body");
          if (body) body.setAttribute("stroke-width", isSelected ? "3" : "1.9");
        });
      } else {
        g.nodes.forEach((n, nIdx) => {
          const rc = (REPO_COLOR[n.repo] || REPO_COLOR.bus).hex;
          const isSelected = canvasState.selectedNodeId === n.id;
          const inJourney = !hasJourney || activeJourney.nodes.includes(n.id);
          const isNeighbor = !canvasState.selectedNodeId || connectedNodesOfSelected.has(n.id);
          const dim = (hasJourney && !inJourney) || (!hasJourney && canvasState.selectedNodeId && !isNeighbor);

          const ng = svgEl("g", {
            class: "eco-svg-clickable",
            role: "button",
            tabindex: "0",
            "aria-label": `${n.title}. ${n.drill ? "Double-click or use Sub-Chart button to drill down." : ""}`,
            "data-node-id": n.id,
            opacity: dim ? "0.34" : "1"
          });

          const clipId = `clip-${canvasState.graphId}-${nIdx}`;
          const clip = svgEl("clipPath", { id: clipId });
          clip.appendChild(svgEl("rect", { x: n.x + 4, y: n.y + 4, width: n.w - 8, height: n.h - 8, rx: 12 }));
          ng.appendChild(clip);

          ng.appendChild(svgEl("rect", {
            class: "eco-node-glow",
            x: n.x - 4, y: n.y - 4, width: n.w + 8, height: n.h + 8, rx: 18,
            fill: "none", stroke: rc, "stroke-width": "2.6", "stroke-opacity": isSelected ? "0.55" : "0"
          }));
          ng.appendChild(svgEl("rect", {
            class: "eco-node-body",
            x: n.x, y: n.y, width: n.w, height: n.h, rx: 14,
            fill: cardFill,
            stroke: rc,
            "stroke-width": isSelected ? "3" : "1.9"
          }));

          ng.appendChild(svgEl("rect", {
            x: n.x + 1, y: n.y + 1, width: n.w - 2, height: 30, rx: 13,
            fill: rc, "fill-opacity": isLight ? "0.15" : "0.22"
          }));

          const contentG = svgEl("g", { "clip-path": `url(#${clipId})` });

          const repoTxt = svgEl("text", {
            x: n.x + 13, y: n.y + 20,
            fill: rc, "font-size": "10.5", "font-weight": "800", "font-family": "ui-monospace, monospace"
          });
          repoTxt.textContent = n.tag;
          contentG.appendChild(repoTxt);

          if (n.drill && n.drill !== canvasState.graphId) {
            const badgeW = 88;
            const bx = n.x + n.w - badgeW - 9, by = n.y + 6;
            const drillG = svgEl("g", { class: "drill-trigger" });
            drillG.appendChild(svgEl("rect", {
              x: bx, y: by, width: badgeW, height: 19, rx: 6,
              fill: rc, "fill-opacity": "0.92"
            }));
            const dt = svgEl("text", {
              x: bx + badgeW / 2, y: by + 13, "text-anchor": "middle",
              fill: "#ffffff", "font-size": "9.8", "font-weight": "800", "font-family": "ui-monospace, monospace"
            });
            dt.textContent = "SUB-CHART ↘";
            drillG.appendChild(dt);
            drillG.addEventListener("click", (ev) => {
              ev.stopPropagation();
              drillIntoGraph(n.drill);
            });
            contentG.appendChild(drillG);
          }

          const titleEl = svgEl("text", {
            x: n.x + 13, y: n.y + 50,
            fill: textMain, "font-size": "13.2", "font-weight": "800"
          });
          titleEl.textContent = n.title;
          contentG.appendChild(titleEl);

          (n.lines || []).forEach((line, li) => {
            const lt = svgEl("text", {
              x: n.x + 13, y: n.y + 71 + li * 18,
              fill: textMuted, "font-size": "11.2", "font-weight": "500"
            });
            lt.textContent = `• ${line}`;
            contentG.appendChild(lt);
          });

          ng.appendChild(contentG);
          ng.appendChild(svgEl("circle", { cx: n.x, cy: n.y + n.h / 2, r: 4, fill: rc }));
          ng.appendChild(svgEl("circle", { cx: n.x + n.w, cy: n.y + n.h / 2, r: 4, fill: rc }));

          ng.addEventListener("click", (ev) => {
            ev.stopPropagation();
            selectCanvasNode(n.id, true, false);
          });
          ng.addEventListener("dblclick", (ev) => {
            ev.stopPropagation();
            if (n.drill && n.drill !== canvasState.graphId) {
              drillIntoGraph(n.drill);
            }
          });
          ng.addEventListener("keydown", (ev) => {
            if (ev.key === "Enter" && ev.shiftKey && n.drill) {
              ev.preventDefault();
              drillIntoGraph(n.drill);
            } else if (ev.key === "Enter" || ev.key === " ") {
              ev.preventDefault();
              selectCanvasNode(n.id, true, false);
            }
          });

          nodesGroup.appendChild(ng);
        });
        renderedNodesKey = nextNodesKey;
      }

      if (fitAfter) {
        fitCanvasToView();
      } else {
        applyWorldTransform();
      }
      renderMinimap();
      renderInspector();
    }

    function applyWorldTransform() {
      const root = document.getElementById("world-root");
      if (root) {
        root.setAttribute("transform", `translate(${canvasState.tx.toFixed(1)}, ${canvasState.ty.toFixed(1)}) scale(${canvasState.scale.toFixed(4)})`);
      }
      document.getElementById("btn-zoom-reset").textContent = `${Math.round(canvasState.scale * 100)}%`;
      const grid = document.getElementById("canvas-grid-bg");
      if (grid) {
        const step = Math.max(12, 24 * canvasState.scale);
        grid.style.backgroundSize = `${step}px ${step}px`;
        grid.style.backgroundPosition = `${canvasState.tx % step}px ${canvasState.ty % step}px`;
      }
      updateMinimapViewport();
    }

    function fitCanvasToView() {
      const vp = document.getElementById("canvas-viewport");
      const g = GRAPHS[canvasState.graphId];
      if (!vp || !g) return;
      const rect = vp.getBoundingClientRect();
      const inspectorReserve = (canvasState.inspectorOpen && rect.width > 820) ? 350 : 24;
      const availW = Math.max(280, rect.width - inspectorReserve - 24);
      const availH = Math.max(240, rect.height - 36);
      const s = Math.max(0.34, Math.min(1.15, Math.min(availW / g.width, availH / g.height)));
      canvasState.scale = s;
      canvasState.tx = (availW - g.width * s) / 2 + 12;
      canvasState.ty = (availH - g.height * s) / 2 + 18;
      applyWorldTransform();
    }

    function zoomAroundPoint(factor, clientX, clientY) {
      const vp = document.getElementById("canvas-viewport");
      const rect = vp.getBoundingClientRect();
      const px = clientX !== undefined ? clientX - rect.left : rect.width / 2;
      const py = clientY !== undefined ? clientY - rect.top : rect.height / 2;

      const prevScale = canvasState.scale;
      const nextScale = Math.max(0.32, Math.min(2.6, prevScale * factor));
      const wx = (px - canvasState.tx) / prevScale;
      const wy = (py - canvasState.ty) / prevScale;
      canvasState.scale = nextScale;
      canvasState.tx = px - wx * nextScale;
      canvasState.ty = py - wy * nextScale;
      applyWorldTransform();
    }

    function centerOnNode(nodeId, targetScale = null) {
      const g = GRAPHS[canvasState.graphId];
      const n = g && g.nodes.find(x => x.id === nodeId);
      if (!n) return;
      const vp = document.getElementById("canvas-viewport");
      const rect = vp.getBoundingClientRect();
      const inspectorReserve = (canvasState.inspectorOpen && rect.width > 820) ? 350 : 0;
      const availW = rect.width - inspectorReserve;
      if (targetScale) canvasState.scale = targetScale;
      canvasState.tx = availW / 2 - (n.x + n.w / 2) * canvasState.scale;
      canvasState.ty = rect.height / 2 - (n.y + n.h / 2) * canvasState.scale;
      applyWorldTransform();
    }

    function selectCanvasNode(nodeId, playSound = true, panTo = false) {
      const g = GRAPHS[canvasState.graphId];
      const n = g && g.nodes.find(x => x.id === nodeId);
      if (!n) return;
      canvasState.selectedNodeId = nodeId;
      canvasState.selectedEdgeIdx = null;
      if (!canvasState.inspectorOpen) setInspectorOpen(true);
      if (playSound) playRepoMotif(n.repo);
      renderActiveGraph(false);
      if (panTo) centerOnNode(nodeId, Math.max(canvasState.scale, 0.82));
    }

    function drillIntoGraph(graphId, focusNodeId = null) {
      if (!GRAPHS[graphId]) return;
      canvasState.graphId = graphId;
      canvasState.journeyId = "all";
      canvasState.selectedEdgeIdx = null;
      canvasState.selectedNodeId = focusNodeId || GRAPHS[graphId].nodes[0].id;
      playRepoMotif(graphId === "ecosystem" ? "pocket" : graphId);
      announce(`Opened ${GRAPHS[graphId].title}`);
      renderActiveGraph(true);
      if (focusNodeId) centerOnNode(focusNodeId, 0.88);
      syncUrlState();
    }

    function renderMinimap() {
      const svg = document.getElementById("minimap-svg");
      const g = GRAPHS[canvasState.graphId];
      if (!svg || !g) return;
      svg.setAttribute("viewBox", `0 0 ${g.width} ${g.height}`);
      svg.innerHTML = "";
      g.zones.forEach(z => {
        svg.appendChild(svgEl("rect", { x: z.x, y: z.y, width: z.w, height: z.h, rx: 16, fill: z.color, "fill-opacity": "0.08" }));
      });
      g.nodes.forEach(n => {
        const rc = (REPO_COLOR[n.repo] || REPO_COLOR.bus).hex;
        svg.appendChild(svgEl("rect", {
          x: n.x, y: n.y, width: n.w, height: n.h, rx: 10,
          fill: rc, "fill-opacity": canvasState.selectedNodeId === n.id ? "0.95" : "0.48"
        }));
      });
      svg.appendChild(svgEl("rect", {
        id: "minimap-vp-rect", x: 0, y: 0, width: 200, height: 120, rx: 8,
        fill: "none", stroke: "#38bdf8", "stroke-width": "18"
      }));
      updateMinimapViewport();
    }

    function updateMinimapViewport() {
      const vpRect = document.getElementById("minimap-vp-rect");
      const vp = document.getElementById("canvas-viewport");
      if (!vpRect || !vp) return;
      const r = vp.getBoundingClientRect();
      const wx = -canvasState.tx / canvasState.scale;
      const wy = -canvasState.ty / canvasState.scale;
      const ww = r.width / canvasState.scale;
      const wh = r.height / canvasState.scale;
      vpRect.setAttribute("x", wx);
      vpRect.setAttribute("y", wy);
      vpRect.setAttribute("width", Math.max(80, ww));
      vpRect.setAttribute("height", Math.max(60, wh));
    }

    function renderInspector() {
      const body = document.getElementById("canvas-inspector-body");
      const g = GRAPHS[canvasState.graphId];
      if (!body || !g) return;
      const nodeMap = Object.fromEntries(g.nodes.map(n => [n.id, n]));

      if (canvasState.selectedEdgeIdx !== null && g.edges[canvasState.selectedEdgeIdx]) {
        const e = g.edges[canvasState.selectedEdgeIdx];
        const fromN = nodeMap[e.from], toN = nodeMap[e.to];
        const wc = WIRE_COLOR[e.kind] || WIRE_COLOR.bridge;
        body.innerHTML = `
          <div class="eco-ins-stack">
            <span class="eco-badge eco-mono" style="color:${wc.hex};border-color:${wc.hex}">● ${wc.name} Wire</span>
            <h4 class="eco-ins-title">${e.label || "Directed Signal Wire"}</h4>
            <div class="eco-ins-box">
              <div><span class="eco-muted-label">Source Port:</span>
                <button type="button" data-jump="${fromN.id}" class="inspector-jump eco-link-btn">${fromN.title}</button>
              </div>
              <div><span class="eco-muted-label">Target Port:</span>
                <button type="button" data-jump="${toN.id}" class="inspector-jump eco-link-btn">${toN.title}</button>
              </div>
            </div>
            <p class="eco-ins-text">
              Transports <strong>${e.label}</strong> from <strong>${fromN.title}</strong> into <strong>${toN.title}</strong> while preserving strict repository and license isolation.
            </p>
          </div>
        `;
        body.querySelectorAll(".inspector-jump").forEach(b => {
          b.addEventListener("click", () => selectCanvasNode(b.dataset.jump, true, true));
        });
        return;
      }

      const n = nodeMap[canvasState.selectedNodeId] || g.nodes[0];
      if (!n) return;
      const rcStyle = REPO_COLOR[n.repo] || REPO_COLOR.bus;
      const incoming = g.edges.filter(e => e.to === n.id);
      const outgoing = g.edges.filter(e => e.from === n.id);

      body.innerHTML = `
        <div class="eco-ins-stack">
          <div class="eco-ins-toprow">
            <span translate="no" class="eco-badge eco-mono ${rcStyle.pill}">${n.repo}</span>
            <button type="button" id="ins-hear-btn" class="eco-btn eco-btn-xs">▶ Hear Motif</button>
          </div>
          <h4 class="eco-ins-title">${n.title}</h4>
          <div class="eco-mono eco-muted-label">${n.tag}</div>

          ${n.drill && n.drill !== canvasState.graphId ? `
            <button type="button" id="ins-drill-btn" class="eco-drill-btn ${rcStyle.pill}">
              <span>Open ${n.drill} Internal Sub-Chart</span>
              <span>↘</span>
            </button>
          ` : ""}

          <p class="eco-ins-box eco-ins-text">${n.detail}</p>

          <div>
            <div class="eco-ins-sec">Architecture Highlights</div>
            <ul class="eco-ins-list">
              ${(n.lines || []).map(l => `<li>▸ ${l}</li>`).join("")}
            </ul>
          </div>

          <div class="eco-ins-ports">
            <div>
              <div class="eco-ins-sec">Incoming Signal Ports (${incoming.length})</div>
              ${incoming.length === 0 ? `<div class="eco-muted-label">Source / Origin Node</div>` :
                `<div class="eco-port-list">${incoming.map(e => `
                  <button type="button" data-jump="${e.from}" class="inspector-jump eco-port-btn">
                    <span class="eco-port-name">← ${nodeMap[e.from]?.title || e.from}</span>
                    <span class="eco-port-meta eco-mono">${e.label}</span>
                  </button>`).join("")}</div>`
              }
            </div>
            <div>
              <div class="eco-ins-sec">Outgoing Signal Ports (${outgoing.length})</div>
              ${outgoing.length === 0 ? `<div class="eco-muted-label">Terminal / Target Sink</div>` :
                `<div class="eco-port-list">${outgoing.map(e => `
                  <button type="button" data-jump="${e.to}" class="inspector-jump eco-port-btn">
                    <span class="eco-port-name">→ ${nodeMap[e.to]?.title || e.to}</span>
                    <span class="eco-port-meta eco-mono">${e.label}</span>
                  </button>`).join("")}</div>`
              }
            </div>
          </div>

          ${n.cmd ? `
            <div class="eco-ins-cmd-block">
              <div class="eco-ins-toprow">
                <span class="eco-ins-sec">CLI / Verification Command</span>
                <button type="button" id="ins-copy-btn" class="eco-btn eco-btn-xs">Copy</button>
              </div>
              <pre translate="no" class="eco-cmd-pre eco-mono">${n.cmd}</pre>
            </div>
          ` : ""}
        </div>
      `;

      document.getElementById("ins-hear-btn")?.addEventListener("click", () => playRepoMotif(n.repo));
      document.getElementById("ins-drill-btn")?.addEventListener("click", () => drillIntoGraph(n.drill));
      document.getElementById("ins-copy-btn")?.addEventListener("click", (ev) => copyCommand(n.cmd, ev.currentTarget));
      body.querySelectorAll(".inspector-jump").forEach(b => {
        b.addEventListener("click", () => selectCanvasNode(b.dataset.jump, true, true));
      });
    }

    function setInspectorOpen(open) {
      canvasState.inspectorOpen = open;
      document.getElementById("canvas-inspector").hidden = !open;
      document.getElementById("btn-open-inspector").hidden = open;
    }

    function animateSignalPackets() {
      if (canvasState.pulsesOn && state.tab === "map") {
        for (const p of activePackets) {
          p.offset = (p.offset + p.speed) % 1;
          try {
            const len = p.pathEl.getTotalLength();
            const pt = p.pathEl.getPointAtLength(p.offset * len);
            p.dot.setAttribute("cx", pt.x.toFixed(1));
            p.dot.setAttribute("cy", pt.y.toFixed(1));
            p.dot.setAttribute("opacity", "0.95");
          } catch (_) {}
        }
      }
      requestAnimationFrame(animateSignalPackets);
    }

    function traceActiveJourney() {
      const g = GRAPHS[canvasState.graphId];
      if (!g) return;
      let j = g.journeys.find(x => x.id === canvasState.journeyId);
      if (!j || j.id === "all") {
        j = g.journeys[1] || g.journeys[0];
        canvasState.journeyId = j.id;
        document.getElementById("journey-select").value = j.id;
        renderActiveGraph(false);
      }
      const seq = j.nodes.length > 0 ? j.nodes : g.nodes.slice(0, 6).map(n => n.id);
      seq.forEach((nid, idx) => {
        setTimeout(() => {
          if (GRAPHS[canvasState.graphId] !== g) return;
          selectCanvasNode(nid, true, true);
        }, idx * 520);
      });
    }

    function toggleCanvasFullscreen() {
      const shell = document.getElementById("canvas-shell");
      canvasState.isFullscreen = !canvasState.isFullscreen;
      shell.classList.toggle("canvas-stage-fs", canvasState.isFullscreen);
      document.getElementById("fs-label").textContent = canvasState.isFullscreen ? "Exit Full Screen (Esc)" : "Full Screen (F)";
      if (canvasState.isFullscreen) {
        if (shell.requestFullscreen) shell.requestFullscreen().catch(() => {});
        announce("Entered Full Screen Architecture Canvas");
      } else {
        if (document.fullscreenElement && document.exitFullscreen) document.exitFullscreen().catch(() => {});
        announce("Exited Full Screen Architecture Canvas");
      }
      setTimeout(() => fitCanvasToView(), 60);
    }

    const state = {
      tab: "map",
      q4Parent: 0,
      q4Bits: [1, 0, 0, 0],
      q4Monk: false,
      auralBar: 0,
      auralBasis: { measurement: true, hypothesis: true, authored: true, listener: true },
      atlasRepo: "all",
      atlasKind: "all",
      atlasQuery: "",
      scopePaused: prefersReducedMotion
    };

    function syncUrlState() {
      const params = new URLSearchParams();
      params.set("tab", state.tab);
      params.set("graph", canvasState.graphId);
      if (state.atlasRepo !== "all") params.set("repo", state.atlasRepo);
      try {
        window.history.replaceState(null, "", `${window.location.pathname}?${params.toString()}`);
      } catch (_) {}
    }

    function loadUrlState() {
      const params = new URLSearchParams(window.location.search);
      if (params.get("tab") && ["map", "labs", "atlas", "matrix"].includes(params.get("tab"))) {
        state.tab = params.get("tab");
      }
      if (params.get("graph") && GRAPHS[params.get("graph")]) {
        canvasState.graphId = params.get("graph");
        canvasState.selectedNodeId = GRAPHS[canvasState.graphId].nodes[0].id;
      }
      if (params.get("repo")) {
        state.atlasRepo = params.get("repo");
        document.getElementById("atlas-repo").value = state.atlasRepo;
      }
    }

    function setTab(tabId) {
      state.tab = tabId;
      document.querySelectorAll(".nav-tab").forEach(btn => {
        const active = btn.dataset.tab === tabId;
        btn.setAttribute("aria-selected", active ? "true" : "false");
        btn.classList.toggle("is-active", active);
      });
      ["map", "labs", "atlas", "matrix"].forEach(id => {
        const panel = document.getElementById(`panel-${id}`);
        if (panel) panel.hidden = id !== tabId;
      });
      if (tabId === "map") setTimeout(() => fitCanvasToView(), 20);
      if (tabId === "labs") { drawQ4Hypercube(); drawAuralTimeline(); }
      syncUrlState();
    }

    const Q4_PARENTS = [
      [
        { name: "C4", midi: 60, f: 0, o: 4, lowName: "B3", lowF: 5, lowO: 1 },
        { name: "E♭4", midi: 63, f: -3, o: 6, lowName: "D4", lowF: 2, lowO: 3 },
        { name: "G♭4", midi: 66, f: -6, o: 8, lowName: "F4", lowF: -1, lowO: 5 },
        { name: "A4", midi: 69, f: 3, o: 2, lowName: "A♭4", lowF: -4, lowO: 7 }
      ],
      [
        { name: "D♭4", midi: 61, f: -5, o: 7, lowName: "C4", lowF: 0, lowO: 4 },
        { name: "E4", midi: 64, f: 4, o: 2, lowName: "E♭4", lowF: -3, lowO: 6 },
        { name: "G4", midi: 67, f: 1, o: 4, lowName: "G♭4", lowF: -6, lowO: 8 },
        { name: "B♭4", midi: 70, f: -2, o: 6, lowName: "A4", lowF: 3, lowO: 2 }
      ],
      [
        { name: "D4", midi: 62, f: 2, o: 3, lowName: "D♭4", lowF: -5, lowO: 7 },
        { name: "F4", midi: 65, f: -1, o: 5, lowName: "E4", lowF: 4, lowO: 2 },
        { name: "A♭4", midi: 68, f: -4, o: 7, lowName: "G4", lowF: 1, lowO: 4 },
        { name: "B4", midi: 71, f: 5, o: 2, lowName: "B♭4", lowF: -2, lowO: 6 }
      ]
    ];

    function classifyQ4Vertex(parentIdx, bits, monkRub) {
      const p = Q4_PARENTS[parentIdx];
      const weight = bits.reduce((a, b) => a + b, 0);
      const notes = p.map((n, i) => bits[i] === 1
        ? { label: n.lowName, midi: n.midi - 1, f: n.lowF, o: n.lowO, lowered: true, rubMidi: monkRub ? n.midi : null }
        : { label: n.name, midi: n.midi, f: n.f, o: n.o, lowered: false, rubMidi: null }
      );
      let barryLabel = "", amadeusLabel = "";
      if (weight === 0) {
        barryLabel = `Parent D${parentIdx} Diminished 7th (Symmetry Hub)`;
        amadeusLabel = "Forte 4-28 [0,3,6,9] · Symmetric Fully Diminished Seventh";
      } else if (weight === 1) {
        const rootNote = notes[bits.indexOf(1)].label.replace(/[0-9]/g, "");
        barryLabel = `${rootNote}7 — “Four Brothers” Dominant Family (1 lowered tone from D${parentIdx})`;
        amadeusLabel = `${rootNote}7 Dominant Seventh (Forte 4-27) · Resolves by P5 or Tritone Sub`;
      } else if (weight === 2) {
        const opp = (bits[0] === 1 && bits[2] === 1) || (bits[1] === 1 && bits[3] === 1);
        barryLabel = opp ? "T₆-Symmetric Dom7♭5 Family (2 tritone-opposite tones lowered)" : "Major 6th Tonic Family (2 adjacent tones lowered)";
        amadeusLabel = opp ? "French +6 / Dominant 7♭5 Whole-Tone Subset (Forte 4-25 [0,2,6,8])" : "Major 6th / Relative Minor 7th (Forte 4-26 [0,3,5,8])";
      } else if (weight === 3) {
        const retainedName = notes[bits.indexOf(0)].label.replace(/[0-9]/g, "");
        barryLabel = `Minor 6th Chord (“Important Minor” / Tonic m6 — 3 tones lowered; ${retainedName} retained from D${parentIdx})`;
        amadeusLabel = "Minor 6th / Enharmonic Half-Diminished Seventh m7♭5 (Forte 4-27)";
      } else {
        barryLabel = "Adjacent Passing Diminished 7th (All 4 tones lowered by 1 semitone)";
        amadeusLabel = "Transposed T₋₁ Forte 4-28 Fully Diminished Seventh";
      }
      if (monkRub && weight > 0) barryLabel += " + Monk Retained-Borrow Semitone Rub!";
      return { weight, notes, barryLabel, amadeusLabel };
    }

    function playQ4Voicing() {
      const info = classifyQ4Vertex(state.q4Parent, state.q4Bits, state.q4Monk);
      const sorted = [...info.notes].sort((a, b) => a.midi - b.midi);
      [sorted[2].midi - 12, sorted[0].midi, sorted[1].midi, sorted[3].midi].forEach((m, i) => playRhodesNote(midiToHz(m), i * 0.025, 1.2, 0.56, 0.28));
      if (state.q4Monk) info.notes.forEach(n => { if (n.rubMidi) playRhodesNote(midiToHz(n.rubMidi), 0.05, 1.0, 0.44, 0.45); });
    }

    function renderQ4Controls() {
      document.querySelectorAll(".q4-parent-btn").forEach(btn => {
        const active = Number(btn.dataset.parent) === state.q4Parent;
        btn.classList.toggle("is-amber-active", active);
      });
      const info = classifyQ4Vertex(state.q4Parent, state.q4Bits, state.q4Monk);
      const parentNotes = Q4_PARENTS[state.q4Parent];
      const container = document.getElementById("q4-voice-toggles");
      container.innerHTML = info.notes.map((n, i) => `
        <button type="button" data-voice="${i}" class="q4-voice-btn eco-voice-btn ${n.lowered ? "is-lowered" : ""}">
          <span class="eco-voice-top">
            <strong class="eco-mono">${n.label}</strong>
            <span class="eco-voice-delta eco-mono">${n.lowered ? "−1半" : "0"}</span>
          </span>
          <span class="eco-voice-sub eco-mono eco-tabular">SL₂(ℤ): (${n.f}, ${n.o}) · p:${parentNotes[i].name}</span>
        </button>
      `).join("");
      container.querySelectorAll(".q4-voice-btn").forEach(btn => {
        btn.addEventListener("click", () => {
          const idx = Number(btn.dataset.voice);
          state.q4Bits[idx] = state.q4Bits[idx] === 1 ? 0 : 1;
          renderQ4Controls(); playQ4Voicing();
        });
      });
      const latticeMath = info.notes.map(n => `<span class="eco-math-chip eco-mono eco-tabular">${n.label}: (f=${n.f}, o=${n.o}) → s=${7*n.f+12*n.o}, d=${4*n.f+7*n.o}</span>`).join(" ");
      document.getElementById("q4-readout").innerHTML = `
        <div class="eco-ins-toprow">
          <strong class="eco-mono">Vertex [${state.q4Bits.join(", ")}] · Hamming Weight ${info.weight}/4</strong>
          <span class="eco-muted-label eco-mono">Drop-2 MIDI: [${info.notes.map(n => n.midi).join(", ")}]</span>
        </div>
        <div class="eco-readout-lines">
          <div><strong class="eco-text-amber" translate="no">barry Lens:</strong> ${info.barryLabel}</div>
          <div><strong class="eco-text-violet" translate="no">amadeus Lens:</strong> ${info.amadeusLabel}</div>
          <div><strong class="eco-text-orange" translate="no">pocket Stance:</strong> Retains <code>drop2_closed/v1</code> alongside <code>shell_3_7</code> &amp; <code>rootless_type_a_b</code> (<code>winner_selected: false</code>) until human listening confirmation.</div>
        </div>
        <div class="eco-chip-wrap">${latticeMath}</div>
      `;
      drawQ4Hypercube();
    }

    function getCanvasFg() {
      return getComputedStyle(document.documentElement).getPropertyValue("--ink").trim() || "#17364d";
    }

    function drawQ4Hypercube() {
      const canvas = document.getElementById("q4-canvas");
      if (!canvas) return;
      const ctx = canvas.getContext("2d"), dpr = window.devicePixelRatio || 1, w = 280, h = 176;
      if (canvas.width !== w * dpr) { canvas.width = w * dpr; canvas.height = h * dpr; }
      ctx.save(); ctx.scale(dpr, dpr); ctx.clearRect(0, 0, w, h);
      const fg = getCanvasFg();
      const layers = [[], [], [], [], []];
      for (let mask = 0; mask < 16; mask++) {
        const b = [(mask>>0)&1, (mask>>1)&1, (mask>>2)&1, (mask>>3)&1];
        layers[b[0]+b[1]+b[2]+b[3]].push({ mask, wt: b[0]+b[1]+b[2]+b[3] });
      }
      const coords = {};
      layers.forEach((grp, wt) => {
        grp.forEach((v, idx) => { coords[v.mask] = { x: 30 + wt * 55, y: h / 2 - ((grp.length - 1) * 24) / 2 + idx * 24, wt }; });
      });
      const activeMask = state.q4Bits[0] | (state.q4Bits[1]<<1) | (state.q4Bits[2]<<2) | (state.q4Bits[3]<<3);
      for (let a = 0; a < 16; a++) {
        for (let bit = 0; bit < 4; bit++) {
          const b = a ^ (1 << bit);
          if (b > a) {
            const touch = a === activeMask || b === activeMask;
            ctx.beginPath(); ctx.moveTo(coords[a].x, coords[a].y); ctx.lineTo(coords[b].x, coords[b].y);
            ctx.strokeStyle = touch ? "#f59e0b" : "rgba(148,163,184,0.28)"; ctx.lineWidth = touch ? 1.8 : 1; ctx.stroke();
          }
        }
      }
      const wtColors = ["#a855f7", "#f59e0b", "#10b981", "#0ea5e9", "#f43f5e"];
      for (let m = 0; m < 16; m++) {
        const c = coords[m], isAct = m === activeMask;
        ctx.beginPath(); ctx.arc(c.x, c.y, isAct ? 7.5 : 4.2, 0, Math.PI * 2);
        ctx.fillStyle = wtColors[c.wt]; ctx.globalAlpha = isAct ? 1 : 0.65; ctx.fill();
        if (isAct) { ctx.lineWidth = 2.2; ctx.strokeStyle = fg; ctx.stroke(); }
      }
      ctx.globalAlpha = 1; ctx.fillStyle = fg; ctx.font = "600 10px ui-monospace, monospace";
      ["W0:dim", "W1:Dom7", "W2:Maj6/♭5", "W3:min6", "W4:dim"].forEach((lbl, wt) => ctx.fillText(lbl, 12 + wt * 53, 168));
      ctx.restore();
    }

    function triggerSynthLabEngine(engineId, vel = 0.75) {
      document.getElementById("metric-corr").textContent = engineId;
      const ctx = ensureAudio();
      if (!ctx) {
        document.getElementById("metric-attack").textContent = audioEnabled ? "Idle" : "Muted";
        document.getElementById("metric-centroid").textContent = audioEnabled ? "Idle" : "Muted";
        return;
      }
      if (state.scopePaused) {
        state.scopePaused = false;
        const pauseBtn = document.getElementById("btn-scope-pause");
        if (pauseBtn) pauseBtn.textContent = "Pause Scope";
        requestAnimationFrame(drawDspScope);
      }
      const morph = Number(document.getElementById("ctrl-morph").value) / 100;
      const drive = Number(document.getElementById("ctrl-drive").value) / 100;
      const space = Number(document.getElementById("ctrl-space").value) / 100;
      const t0 = ctx.currentTime;

      if (engineId === "velocity_rhodes") {
        [51, 58, 62, 65, 70].forEach((m, idx) => playRhodesNote(midiToHz(m), idx * 0.022, 0.7 + space * 1.3, vel, drive + (vel > 0.8 ? 0.55 : 0.1)));
      } else if (engineId === "vocal_pad") {
        const dur = 1.4 + space * 1.3;
        const bus = ctx.createGain();
        bus.gain.setValueAtTime(0.0001, t0);
        bus.gain.linearRampToValueAtTime(0.3 * vel, t0 + 0.26);
        bus.gain.exponentialRampToValueAtTime(0.0008, t0 + dur);
        [146.83, 220.0, 277.18, 329.63].forEach((f, idx) => {
          const osc = ctx.createOscillator(); osc.type = "sawtooth";
          osc.frequency.setValueAtTime(f * (1 + (idx - 1.5) * 0.003), t0);
          osc.frequency.linearRampToValueAtTime(f * 0.974, t0 + dur);
          osc.connect(bus); osc.start(t0 + idx * 0.03); osc.stop(t0 + dur + 0.05);
        });
        [{ s: 730, e: 320 + morph * 240, q: 7, g: 0.55 }, { s: 1090 + morph * 350, e: 700, q: 9, g: 0.4 }, { s: 2440, e: 2290, q: 11, g: 0.2 }].forEach(fm => {
          const bp = ctx.createBiquadFilter(); bp.type = "bandpass"; bp.Q.value = fm.q;
          bp.frequency.setValueAtTime(fm.s, t0); bp.frequency.exponentialRampToValueAtTime(fm.e, t0 + dur * 0.85);
          const fg = ctx.createGain(); fg.gain.value = fm.g;
          bus.connect(bp); bp.connect(fg); fg.connect(masterGain);
        });
      } else if (engineId === "hand_drums") {
        const helm = ctx.createOscillator(), helmEnv = ctx.createGain();
        helm.type = "sine"; helm.frequency.setValueAtTime(128, t0 + 0.004); helm.frequency.exponentialRampToValueAtTime(78, t0 + 0.075);
        helmEnv.gain.setValueAtTime(0.0001, t0); helmEnv.gain.linearRampToValueAtTime(0.55 * vel, t0 + 0.006); helmEnv.gain.exponentialRampToValueAtTime(0.0008, t0 + 0.4 + space * 0.25);
        helm.connect(helmEnv); helmEnv.connect(masterGain); helm.start(t0); helm.stop(t0 + 0.68);
        const ts = t0 + 0.28, nBuf = ctx.createBuffer(1, Math.floor(ctx.sampleRate * 0.14), ctx.sampleRate), d = nBuf.getChannelData(0);
        for (let i = 0; i < d.length; i++) d[i] = (Math.random() * 2 - 1) * Math.exp(-i / (ctx.sampleRate * 0.012));
        const slap = ctx.createBufferSource(); slap.buffer = nBuf;
        [740, 1180, 1640].forEach((mf, idx) => {
          const bp = ctx.createBiquadFilter(); bp.type = "bandpass"; bp.frequency.value = mf * (0.85 + morph * 0.3); bp.Q.value = 5.5;
          const g = ctx.createGain(); g.gain.value = (0.45 - idx * 0.1) * vel;
          slap.connect(bp); bp.connect(g); g.connect(masterGain);
        });
        slap.start(ts);
      } else if (engineId === "foley_morph") {
        const decay = 0.15 + morph * 1.4 + space * 0.8;
        [293.66, 440.0, 554.37, 659.25, 880.0].forEach((f, idx) => {
          const hit = t0 + idx * 0.055, osc = ctx.createOscillator(), env = ctx.createGain();
          osc.type = morph > 0.55 ? "triangle" : "sine"; osc.frequency.setValueAtTime(f * (idx % 2 === 0 ? 1 : 2.002), hit);
          env.gain.setValueAtTime(0.0001, hit); env.gain.linearRampToValueAtTime(0.2 * vel, hit + 0.002); env.gain.exponentialRampToValueAtTime(0.0006, hit + decay);
          osc.connect(env); env.connect(masterGain); osc.start(hit); osc.stop(hit + decay + 0.05);
        });
      } else if (engineId === "techno_kick") {
        const osc = ctx.createOscillator(), shaper = ctx.createWaveShaper(), env = ctx.createGain();
        osc.type = "sine"; osc.frequency.setValueAtTime(240 + morph * 140, t0); osc.frequency.exponentialRampToValueAtTime(82, t0 + 0.022); osc.frequency.exponentialRampToValueAtTime(43.65, t0 + 0.085);
        shaper.curve = makeDriveCurve(drive * 0.7);
        env.gain.setValueAtTime(0.0001, t0); env.gain.linearRampToValueAtTime(0.62 * vel, t0 + 0.0025); env.gain.exponentialRampToValueAtTime(0.22 * vel, t0 + 0.16); env.gain.exponentialRampToValueAtTime(0.0008, t0 + 0.55 + space * 0.35);
        osc.connect(shaper); shaper.connect(env); env.connect(masterGain); osc.start(t0); osc.stop(t0 + 0.95);
      } else if (engineId === "unison_ladder") {
        const dur = 1.15 + space * 0.9, filter = ctx.createBiquadFilter(), shaper = ctx.createWaveShaper(), env = ctx.createGain();
        filter.type = "lowpass"; filter.Q.value = 3.5 + drive * 9;
        filter.frequency.setValueAtTime(180, t0); filter.frequency.exponentialRampToValueAtTime(320 + morph * 4200, t0 + 0.18); filter.frequency.exponentialRampToValueAtTime(280 + morph * 900, t0 + dur);
        shaper.curve = makeDriveCurve(drive);
        env.gain.setValueAtTime(0.0001, t0); env.gain.linearRampToValueAtTime(0.26 * vel, t0 + 0.025); env.gain.exponentialRampToValueAtTime(0.0008, t0 + dur);
        filter.connect(shaper); shaper.connect(env); env.connect(masterGain);
        [130.81, 196.0, 246.94, 293.66].forEach(bf => [-14, 0, 14].forEach(c => {
          const o = ctx.createOscillator(); o.type = "sawtooth"; o.frequency.value = bf; o.detune.value = c; o.connect(filter); o.start(t0); o.stop(t0 + dur + 0.04);
        }));
      } else {
        [196.0, 293.66, 369.99, 440.0, 587.33].forEach((f, idx) => {
          const hit = t0 + idx * 0.065, dur = 0.75 + space * 0.9, o = ctx.createOscillator(), lp = ctx.createBiquadFilter(), env = ctx.createGain();
          o.type = "sawtooth"; o.frequency.setValueAtTime(f, hit);
          lp.type = "lowpass"; lp.frequency.setValueAtTime(900 + morph * 3600, hit); lp.frequency.exponentialRampToValueAtTime(f * 1.4, hit + dur * 0.75);
          env.gain.setValueAtTime(0.0001, hit); env.gain.linearRampToValueAtTime(0.24 * vel, hit + 0.003); env.gain.exponentialRampToValueAtTime(0.0007, hit + dur);
          o.connect(lp); lp.connect(env); env.connect(masterGain); o.start(hit); o.stop(hit + dur + 0.04);
        });
      }
    }

    function drawDspScope() {
      const canvas = document.getElementById("dsp-canvas");
      if (!canvas) return;
      const ctx = canvas.getContext("2d"), dpr = window.devicePixelRatio || 1, w = 560, h = 170;
      if (canvas.width !== w * dpr) { canvas.width = w * dpr; canvas.height = h * dpr; }
      ctx.save(); ctx.scale(dpr, dpr); ctx.clearRect(0, 0, w, h);
      const fg = getCanvasFg(), splitX = 345;
      ctx.strokeStyle = "rgba(148,163,184,0.22)"; ctx.beginPath(); ctx.moveTo(0, h/2); ctx.lineTo(splitX-10, h/2); ctx.moveTo(splitX, 10); ctx.lineTo(splitX, h-10); ctx.stroke();
      const timeBuf = new Uint8Array(analyser ? analyser.fftSize : 512), freqBuf = new Uint8Array(analyser ? analyser.frequencyBinCount : 256);
      if (analyser && audioEnabled) {
        analyser.getByteTimeDomainData(timeBuf);
        analyser.getByteFrequencyData(freqBuf);
        const floatTimeBuf = new Float32Array(analyser.fftSize);
        const floatFreqBuf = new Float32Array(analyser.frequencyBinCount);
        analyser.getFloatTimeDomainData(floatTimeBuf);
        analyser.getFloatFrequencyData(floatFreqBuf);
        let peak = 0;
        for (let i = 0; i < floatTimeBuf.length; i++) {
          const amp = Math.abs(floatTimeBuf[i]);
          if (amp > peak) peak = amp;
        }
        let weightedHz = 0, magSum = 0;
        const binHz = (audioCtx ? audioCtx.sampleRate : 48000) / analyser.fftSize;
        for (let k = 1; k < floatFreqBuf.length; k++) {
          const db = floatFreqBuf[k];
          if (Number.isFinite(db) && db > -140) {
            const linMag = Math.pow(10, db / 20);
            weightedHz += k * binHz * linMag;
            magSum += linMag;
          }
        }
        const atkEl = document.getElementById("metric-attack");
        const cenEl = document.getElementById("metric-centroid");
        if (atkEl) atkEl.textContent = peak > 0.004 ? `${(20 * Math.log10(peak)).toFixed(1)} dBFS` : "Idle";
        if (cenEl) cenEl.textContent = magSum > 1e-6 && peak > 0.004 ? `${new Intl.NumberFormat().format(Math.round(weightedHz / magSum))} Hz` : "Idle";
      } else {
        timeBuf.fill(128);
        const atkEl = document.getElementById("metric-attack");
        const cenEl = document.getElementById("metric-centroid");
        if (atkEl) atkEl.textContent = audioEnabled ? "Idle" : "Muted";
        if (cenEl) cenEl.textContent = audioEnabled ? "Idle" : "Muted";
      }
      ctx.beginPath();
      const sliceW = (splitX - 18) / timeBuf.length;
      for (let i = 0; i < timeBuf.length; i++) {
        const x = 8 + i * sliceW, y = h / 2 + ((timeBuf[i] - 128) / 128) * (h * 0.4);
        i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
      }
      ctx.strokeStyle = "#06b6d4"; ctx.lineWidth = 2; ctx.stroke();
      [
        { name: "sub", bins: [1, 4], color: "#10b981" },
        { name: "low_mid", bins: [4, 12], color: "#0ea5e9" },
        { name: "mid", bins: [12, 36], color: "#8b5cf6" },
        { name: "pres", bins: [36, 96], color: "#f59e0b" },
        { name: "air", bins: [96, 200], color: "#f43f5e" }
      ].forEach((b, idx) => {
        let sum = 0, cnt = 0;
        if (analyser && audioEnabled) { for (let k = b.bins[0]; k < Math.min(b.bins[1], freqBuf.length); k++) { sum += freqBuf[k]; cnt++; } }
        const barH = Math.max(6, (cnt > 0 ? (sum / cnt) / 255 : 0.06) * 118), bx = splitX + 16 + idx * 38;
        ctx.fillStyle = b.color; ctx.globalAlpha = 0.85; ctx.beginPath(); ctx.roundRect(bx, h - 28 - barH, 26, barH, 5); ctx.fill();
        ctx.globalAlpha = 1; ctx.fillStyle = fg; ctx.font = "600 10px ui-monospace, monospace"; ctx.fillText(b.name, bx, h - 12);
      });
      ctx.fillStyle = fg; ctx.globalAlpha = 0.72; ctx.font = "600 10px ui-monospace, monospace";
      ctx.fillText("WEB AUDIO OSCILLOSCOPE", 10, 16); ctx.fillText("5-BAND SPECTRUM", splitX + 16, 16);
      ctx.restore();
      if (!state.scopePaused) requestAnimationFrame(drawDspScope);
    }

    const AURAL_BARS = [
      { bar: 1, chord: "E♭m9", midi: [51, 58, 61, 65, 68], rms: 0.78, sub: 0.72, lufs: -14.2, dropout: false, note: "Warm Rhodes + tight sub kick lock (step 0 +0.4ms)" },
      { bar: 2, chord: "A♭13", midi: [44, 56, 60, 63, 65], rms: 0.82, sub: 0.74, lufs: -13.8, dropout: false, note: "Tritone guide-tone smooth voice-leading (-2 semitones L1)" },
      { bar: 3, chord: "D♭maj9", midi: [49, 56, 60, 63, 68], rms: 0.76, sub: 0.69, lufs: -14.5, dropout: false, note: "Tonic arrival; 4:3 triplet hi-hat swing ratio 0.61" },
      { bar: 4, chord: "B♭7alt", midi: [46, 56, 62, 65, 69], rms: 0.85, sub: 0.70, lufs: -13.4, dropout: false, note: "Competing hypothesis: E7#11 tritone twin retained (auto_edit: false)" },
      { bar: 5, chord: "E♭m9", midi: [51, 58, 61, 65, 68], rms: 0.64, sub: 0.16, lufs: -16.9, dropout: true, note: "x.pocket.low_end_dropouts flagged: -15.4 dB sub cut (filter break)" },
      { bar: 6, chord: "Fø7 → B♭7♭9", midi: [53, 59, 63, 68], rms: 0.79, sub: 0.68, lufs: -14.0, dropout: false, note: "Bass returns cleanly on Beat 1; minor iiø7–V7alt turnaround" },
      { bar: 7, chord: "G♭maj7#11", midi: [54, 61, 65, 68, 72], rms: 0.88, sub: 0.79, lufs: -12.9, dropout: false, note: "Deceptive Lydian lift; listener marked favorite voicing warmth" },
      { bar: 8, chord: "Cø7 → F7alt", midi: [48, 58, 63, 66, 70], rms: 0.81, sub: 0.71, lufs: -13.7, dropout: false, note: "Phrase turnaround occurrence #2 (distinct from Bar 4 occurrence)" }
    ];

    function selectAuralBar(idx, playSound = true) {
      state.auralBar = idx;
      const b = AURAL_BARS[idx];
      if (playSound) b.midi.forEach((m, i) => playRhodesNote(midiToHz(m), i * 0.02, 0.9, b.dropout && i === 0 ? 0.18 : 0.54, 0.24));
      document.querySelectorAll(".aural-bar-btn").forEach(btn => {
        const act = Number(btn.dataset.bar) === idx;
        btn.classList.toggle("is-emerald-active", act);
      });
      const sF = idx * 96000, eF = (idx + 1) * 96000;
      document.getElementById("aural-inspector").innerHTML = `
        <div class="eco-readout-box eco-tabular">
          <div class="eco-ins-sec">Explicit Multi-Clock Coordinates (Bar ${b.bar} · 120.0 BPM · 48&nbsp;kHz)</div>
          <div class="eco-mono eco-text-emerald">source_frames: [${sF}, ${eF}) <span class="eco-muted-label">(end-exclusive)</span></div>
          <div class="eco-mono eco-text-sky">arrangement_qn: {"start": {"n": ${idx*4}, "d": 1}, "dur": {"n": 4, "d": 1}}</div>
          <div class="eco-mono eco-muted-label">source.sha256: e3b0c44298fc1c149afbf4c8…7852b855</div>
          <div class="eco-ins-text">${b.note}</div>
        </div>
        <div class="eco-readout-box">
          <div class="eco-ins-sec">SQLite <code>records</code> Table Rows @ [${sF}, ${eF})</div>
          <pre translate="no" class="eco-cmd-pre eco-mono">[
  {"layer": "signal.window", "basis": "measurement", "lufs": ${b.lufs}, "sub_ratio": ${b.sub}${b.dropout ? ', "dropout": true' : ""}},
  {"layer": "harmony.chord", "basis": "hypothesis", "symbol": "${b.chord}", "profile": "jazz_v1", "automatic_edit_authorized": false},
  {"layer": "structure.phrase", "basis": "authored", "actor": "music_maker", "bar_index": ${b.bar}, "occurrence_id": "occ_A_${b.bar}"},
  {"layer": "x.pocket.feedback", "basis": "listener", "actor_kind": "human", "verdict": "keep"}
]</pre>
        </div>
      `;
      drawAuralTimeline();
    }

    function drawAuralTimeline() {
      const canvas = document.getElementById("aural-canvas");
      if (!canvas) return;
      const ctx = canvas.getContext("2d"), dpr = window.devicePixelRatio || 1, w = 980, h = 188, barW = w / 8;
      if (canvas.width !== w * dpr) { canvas.width = w * dpr; canvas.height = h * dpr; }
      ctx.save(); ctx.scale(dpr, dpr); ctx.clearRect(0, 0, w, h);
      const fg = getCanvasFg();
      AURAL_BARS.forEach((b, idx) => {
        const x0 = idx * barW;
        if (idx === state.auralBar) { ctx.fillStyle = "rgba(16,185,129,0.11)"; ctx.fillRect(x0, 0, barW, h); }
        if (state.auralBasis.measurement && b.dropout) {
          ctx.fillStyle = "rgba(244,63,94,0.16)"; ctx.fillRect(x0 + 2, 6, barW - 4, 92);
          ctx.fillStyle = "#f43f5e"; ctx.font = "700 10px ui-monospace, monospace"; ctx.fillText("LOW-END DROPOUT", x0 + 10, 20);
        }
        if (state.auralBasis.measurement) {
          for (let sw = 0; sw < 4; sw++) {
            const jit = 0.92 + ((idx * 3 + sw) % 3) * 0.06, totH = Math.round(b.rms * jit * 68), subH = Math.round(b.sub * jit * 54);
            const wx = x0 + 10 + sw * ((barW - 20) / 4), bw = (barW - 36) / 4;
            ctx.fillStyle = "rgba(14,165,233,0.42)"; ctx.beginPath(); ctx.roundRect(wx, 94 - totH, bw, totH, 3); ctx.fill();
            ctx.fillStyle = "#10b981"; ctx.beginPath(); ctx.roundRect(wx, 94 - subH, bw, subH, 3); ctx.fill();
          }
        }
        if (state.auralBasis.hypothesis) {
          for (let beat = 0; beat < 4; beat++) {
            const tx = x0 + 12 + beat * ((barW - 24) / 4);
            ctx.strokeStyle = "#f59e0b"; ctx.lineWidth = beat === 0 ? 2.4 : 1.3;
            ctx.beginPath(); ctx.moveTo(tx, 104); ctx.lineTo(tx, 118); ctx.stroke();
          }
          ctx.fillStyle = "rgba(245,158,11,0.18)"; ctx.beginPath(); ctx.roundRect(x0 + 6, 124, barW - 12, 22, 6); ctx.fill();
          ctx.fillStyle = fg; ctx.font = "700 11px ui-monospace, monospace"; ctx.fillText(b.chord, x0 + 12, 139);
        }
        if (state.auralBasis.authored) {
          ctx.strokeStyle = "rgba(139,92,246,0.55)"; ctx.lineWidth = idx === 0 || idx === 4 ? 2.2 : 1;
          ctx.beginPath(); ctx.moveTo(x0, 6); ctx.lineTo(x0, h - 6); ctx.stroke();
          if (idx === 0 || idx === 4) { ctx.fillStyle = "#8b5cf6"; ctx.font = "700 10px ui-monospace, monospace"; ctx.fillText(idx === 0 ? "BAR 1 ANCHOR" : "PHRASE B", x0 + 6, 162); }
        }
        if (state.auralBasis.listener && (idx === 0 || idx === 4 || idx === 6)) {
          ctx.fillStyle = "#06b6d4"; ctx.beginPath(); ctx.arc(x0 + barW - 16, 168, 5, 0, Math.PI * 2); ctx.fill();
          ctx.font = "600 9.5px ui-monospace, monospace"; ctx.fillText("human✓", x0 + barW - 60, 171);
        }
      });
      ctx.strokeStyle = "#10b981"; ctx.lineWidth = 2.4; ctx.strokeRect(state.auralBar * barW + 1.5, 1.5, barW - 3, h - 3);
      ctx.restore();
    }

    function renderAtlas() {
      const q = state.atlasQuery.trim().toLowerCase();
      const filtered = ATLAS_ITEMS.filter(item => {
        if (state.atlasRepo !== "all" && item.repo !== state.atlasRepo) return false;
        if (state.atlasKind !== "all" && item.kind !== state.atlasKind) return false;
        if (!q) return true;
        return item.name.toLowerCase().includes(q) || item.meta.toLowerCase().includes(q) || item.desc.toLowerCase().includes(q) || item.cmd.toLowerCase().includes(q) || item.repo.toLowerCase().includes(q);
      });
      document.getElementById("atlas-count").textContent = `${filtered.length} of ${ATLAS_ITEMS.length} items`;
      const grid = document.getElementById("atlas-grid"), empty = document.getElementById("atlas-empty");
      if (filtered.length === 0) { grid.innerHTML = ""; empty.hidden = false; return; }
      empty.hidden = true;
      grid.innerHTML = filtered.map((item, idx) => `
        <div class="eco-atlas-card">
          <div class="eco-atlas-body">
            <div class="eco-ins-toprow">
              <span translate="no" class="eco-badge eco-mono ${REPO_COLOR[item.repo].pill}">${item.repo}</span>
              <span class="eco-muted-label">${item.kind}</span>
            </div>
            <h4 translate="no" class="eco-atlas-title">${item.name}</h4>
            <div class="eco-mono eco-muted-label">${item.meta}</div>
            <p class="eco-atlas-desc">${item.desc}</p>
          </div>
          <div class="eco-atlas-foot">
            <code translate="no" class="eco-atlas-cmd eco-mono">${item.cmd}</code>
            <button type="button" data-cmd-idx="${idx}" class="atlas-copy-btn eco-btn eco-btn-xs">Copy</button>
          </div>
        </div>
      `).join("");
      grid.querySelectorAll(".atlas-copy-btn").forEach(btn => {
        const item = filtered[Number(btn.dataset.cmdIdx)];
        btn.addEventListener("click", () => copyCommand(item.cmd, btn));
      });
    }

    function init() {
      if (!document.getElementById("ecosystem-studio")) return;
      loadUrlState();

      document.getElementById("btn-audio-toggle").addEventListener("click", () => {
        audioEnabled = !audioEnabled;
        if (masterGain && audioCtx) {
          masterGain.gain.cancelScheduledValues(audioCtx.currentTime);
          masterGain.gain.setValueAtTime(audioEnabled ? masterVol * 0.55 : 0, audioCtx.currentTime);
        }
        document.getElementById("audio-label").textContent = audioEnabled ? "Studio Audio: On" : "Studio Audio: Muted";
        const dot = document.getElementById("audio-dot");
        dot.classList.toggle("eco-dot-on", audioEnabled);
        dot.classList.toggle("eco-dot-off", !audioEnabled);
        announce(audioEnabled ? "Studio audio enabled" : "Studio audio muted");
      });
      document.getElementById("master-volume").addEventListener("input", (e) => {
        masterVol = Number(e.target.value) / 100;
        document.getElementById("volume-readout").textContent = `${e.target.value}%`;
        if (masterGain && audioCtx) {
          masterGain.gain.cancelScheduledValues(audioCtx.currentTime);
          masterGain.gain.setValueAtTime(audioEnabled ? masterVol * 0.55 : 0, audioCtx.currentTime);
        }
      });
      document.getElementById("btn-play-fanfare").addEventListener("click", () => {
        [48, 55, 62, 64, 67, 71, 78].forEach((m, i) => playRhodesNote(midiToHz(m), i * 0.045, 1.4, 0.52, 0.22));
      });

      const tabs = Array.from(document.querySelectorAll(".nav-tab"));
      tabs.forEach((btn, idx) => {
        btn.addEventListener("click", () => setTab(btn.dataset.tab));
        btn.addEventListener("keydown", (e) => {
          if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
            e.preventDefault();
            const next = tabs[(idx + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
            next.focus(); setTab(next.dataset.tab);
          }
        });
      });

      document.querySelectorAll(".graph-pill").forEach(btn => {
        btn.addEventListener("click", () => drillIntoGraph(btn.dataset.graph));
      });
      document.getElementById("btn-back-master").addEventListener("click", () => drillIntoGraph("ecosystem"));

      document.getElementById("btn-zoom-in").addEventListener("click", () => zoomAroundPoint(1.22));
      document.getElementById("btn-zoom-out").addEventListener("click", () => zoomAroundPoint(1 / 1.22));
      document.getElementById("btn-zoom-reset").addEventListener("click", () => { canvasState.scale = 1.0; applyWorldTransform(); });
      document.getElementById("btn-fit-view").addEventListener("click", fitCanvasToView);
      document.getElementById("btn-toggle-minimap").addEventListener("click", (e) => {
        canvasState.minimapVisible = !canvasState.minimapVisible;
        document.getElementById("minimap-box").hidden = !canvasState.minimapVisible;
        e.currentTarget.setAttribute("aria-pressed", canvasState.minimapVisible ? "true" : "false");
      });
      const pulseBtn = document.getElementById("btn-toggle-pulses");
      pulseBtn.textContent = canvasState.pulsesOn ? "Pulses: On" : "Pulses: Off";
      pulseBtn.addEventListener("click", () => {
        canvasState.pulsesOn = !canvasState.pulsesOn;
        pulseBtn.textContent = canvasState.pulsesOn ? "Pulses: On" : "Pulses: Off";
        document.querySelectorAll("#world-packets circle").forEach(c => c.setAttribute("opacity", canvasState.pulsesOn ? "0.95" : "0"));
      });
      document.getElementById("btn-fullscreen").addEventListener("click", toggleCanvasFullscreen);
      document.getElementById("btn-close-inspector").addEventListener("click", () => setInspectorOpen(false));
      document.getElementById("btn-open-inspector").addEventListener("click", () => setInspectorOpen(true));

      document.querySelectorAll(".wire-pill").forEach(btn => {
        btn.addEventListener("click", () => {
          canvasState.wireFilter = btn.dataset.wire;
          document.querySelectorAll(".wire-pill").forEach(b => {
            const active = canvasState.wireFilter === "all" ? b.dataset.wire === "all" : b.dataset.wire === canvasState.wireFilter;
            b.classList.toggle("is-selected", active);
            b.style.opacity = (canvasState.wireFilter === "all" || b.dataset.wire === canvasState.wireFilter || b.dataset.wire === "all") ? "1" : "0.42";
          });
          renderActiveGraph(false);
        });
      });
      document.getElementById("journey-select").addEventListener("change", (e) => {
        canvasState.journeyId = e.target.value;
        canvasState.selectedNodeId = null;
        renderActiveGraph(false);
      });
      document.getElementById("btn-step-journey").addEventListener("click", traceActiveJourney);

      const allGraphNodes = [];
      for (const [gid, g] of Object.entries(GRAPHS)) {
        g.nodes.forEach(n => allGraphNodes.push({ gid, gTitle: gid === "ecosystem" ? "Master" : gid, node: n }));
      }
      const searchInput = document.getElementById("canvas-node-search");
      const searchResults = document.getElementById("canvas-search-results");
      searchInput.addEventListener("input", () => {
        const q = searchInput.value.trim().toLowerCase();
        if (!q) { searchResults.hidden = true; return; }
        const matches = allGraphNodes.filter(item =>
          item.node.title.toLowerCase().includes(q) ||
          item.node.tag.toLowerCase().includes(q) ||
          item.node.detail.toLowerCase().includes(q) ||
          (item.node.lines || []).some(l => l.toLowerCase().includes(q))
        ).slice(0, 12);
        searchResults.replaceChildren();
        if (matches.length === 0) {
          const emptyEl = document.createElement("div");
          emptyEl.className = "eco-omni-empty";
          emptyEl.textContent = `No schematic nodes matched “${q}”.`;
          searchResults.append(emptyEl);
        } else {
          matches.forEach((m) => {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "omni-item eco-omni-item";
            const textWrap = document.createElement("span");
            textWrap.className = "eco-omni-text";
            const titleStrong = document.createElement("strong");
            titleStrong.textContent = m.node.title;
            const tagSpan = document.createElement("span");
            tagSpan.className = "eco-mono eco-muted-label";
            tagSpan.textContent = m.node.tag;
            textWrap.append(titleStrong, tagSpan);
            const badge = document.createElement("span");
            badge.setAttribute("translate", "no");
            badge.className = `eco-badge eco-mono ${(REPO_COLOR[m.node.repo] || REPO_COLOR.bus).pill}`;
            badge.textContent = m.gTitle;
            btn.append(textWrap, badge);
            btn.addEventListener("click", () => {
              searchResults.hidden = true;
              searchInput.value = "";
              if (canvasState.graphId !== m.gid) {
                drillIntoGraph(m.gid, m.node.id);
              } else {
                selectCanvasNode(m.node.id, true, true);
              }
            });
            searchResults.append(btn);
          });
        }
        searchResults.hidden = false;
      });
      document.addEventListener("click", (e) => {
        if (!searchResults.contains(e.target) && e.target !== searchInput) searchResults.hidden = true;
      });

      const vp = document.getElementById("canvas-viewport");
      vp.addEventListener("pointerdown", (e) => {
        if (e.target.closest("[data-node-id], [data-edge-idx], .drill-trigger")) return;
        canvasState.dragging = true;
        canvasState.dragStartX = e.clientX;
        canvasState.dragStartY = e.clientY;
        canvasState.dragOriginTx = canvasState.tx;
        canvasState.dragOriginTy = canvasState.ty;
        vp.classList.add("grabbing-cursor");
        vp.setPointerCapture(e.pointerId);
      });
      vp.addEventListener("pointermove", (e) => {
        if (!canvasState.dragging) return;
        canvasState.tx = canvasState.dragOriginTx + (e.clientX - canvasState.dragStartX);
        canvasState.ty = canvasState.dragOriginTy + (e.clientY - canvasState.dragStartY);
        applyWorldTransform();
      });
      const endDrag = (e) => {
        if (!canvasState.dragging) return;
        canvasState.dragging = false;
        vp.classList.remove("grabbing-cursor");
        try { vp.releasePointerCapture(e.pointerId); } catch (_) {}
      };
      vp.addEventListener("pointerup", endDrag);
      vp.addEventListener("pointercancel", endDrag);

      vp.addEventListener("click", (e) => {
        if (!e.target.closest("[data-node-id], [data-edge-idx]") && Math.hypot(e.clientX - canvasState.dragStartX, e.clientY - canvasState.dragStartY) < 5) {
          canvasState.selectedNodeId = null;
          canvasState.selectedEdgeIdx = null;
          renderActiveGraph(false);
        }
      });

      vp.addEventListener("wheel", (e) => {
        e.preventDefault();
        const factor = Math.exp(-e.deltaY * 0.0016);
        zoomAroundPoint(factor, e.clientX, e.clientY);
      }, { passive: false });

      vp.addEventListener("keydown", (e) => {
        if (e.target !== vp) return;
        const step = 55;
        if (e.key === "ArrowLeft") { e.preventDefault(); canvasState.tx += step; applyWorldTransform(); }
        else if (e.key === "ArrowRight") { e.preventDefault(); canvasState.tx -= step; applyWorldTransform(); }
        else if (e.key === "ArrowUp") { e.preventDefault(); canvasState.ty += step; applyWorldTransform(); }
        else if (e.key === "ArrowDown") { e.preventDefault(); canvasState.ty -= step; applyWorldTransform(); }
        else if (e.key === "+" || e.key === "=") { e.preventDefault(); zoomAroundPoint(1.2); }
        else if (e.key === "-") { e.preventDefault(); zoomAroundPoint(1 / 1.2); }
        else if (e.key === "0") { e.preventDefault(); fitCanvasToView(); }
      });

      document.getElementById("minimap-svg").addEventListener("click", (e) => {
        const g = GRAPHS[canvasState.graphId];
        const r = e.currentTarget.getBoundingClientRect();
        const wx = ((e.clientX - r.left) / r.width) * g.width;
        const wy = ((e.clientY - r.top) / r.height) * g.height;
        const vpr = vp.getBoundingClientRect();
        canvasState.tx = vpr.width / 2 - wx * canvasState.scale;
        canvasState.ty = vpr.height / 2 - wy * canvasState.scale;
        applyWorldTransform();
      });

      document.querySelectorAll(".q4-parent-btn").forEach(btn => btn.addEventListener("click", () => { state.q4Parent = Number(btn.dataset.parent); renderQ4Controls(); playQ4Voicing(); }));
      document.getElementById("q4-monk-toggle").addEventListener("change", (e) => { state.q4Monk = e.target.checked; renderQ4Controls(); playQ4Voicing(); });
      document.querySelectorAll(".q4-preset").forEach(btn => btn.addEventListener("click", () => { state.q4Bits = btn.dataset.bits.split(",").map(Number); renderQ4Controls(); playQ4Voicing(); }));
      document.getElementById("btn-q4-play").addEventListener("click", playQ4Voicing);

      document.querySelectorAll(".vel-strike").forEach(btn => btn.addEventListener("click", () => triggerSynthLabEngine(document.getElementById("synth-engine-select").value, Number(btn.dataset.vel))));
      document.getElementById("synth-engine-select").addEventListener("change", (e) => triggerSynthLabEngine(e.target.value, 0.72));
      ["morph", "drive", "space"].forEach(k => {
        const inp = document.getElementById(`ctrl-${k}`);
        inp.addEventListener("input", () => { document.getElementById(`val-${k}`).textContent = (Number(inp.value) / 100).toFixed(2); });
      });
      const pauseBtn = document.getElementById("btn-scope-pause");
      pauseBtn.textContent = state.scopePaused ? "Resume Scope" : "Pause Scope";
      pauseBtn.addEventListener("click", () => {
        state.scopePaused = !state.scopePaused;
        pauseBtn.textContent = state.scopePaused ? "Resume Scope" : "Pause Scope";
        if (!state.scopePaused) requestAnimationFrame(drawDspScope);
      });

      document.querySelectorAll(".basis-btn").forEach(btn => btn.addEventListener("click", () => {
        const b = btn.dataset.basis; state.auralBasis[b] = !state.auralBasis[b];
        btn.setAttribute("aria-pressed", state.auralBasis[b] ? "true" : "false");
        btn.style.opacity = state.auralBasis[b] ? "1" : "0.38";
        drawAuralTimeline();
      }));
      document.querySelectorAll(".aural-bar-btn").forEach(btn => btn.addEventListener("click", () => selectAuralBar(Number(btn.dataset.bar), true)));
      document.getElementById("aural-canvas").addEventListener("click", (e) => {
        const r = e.currentTarget.getBoundingClientRect();
        selectAuralBar(Math.min(7, Math.max(0, Math.floor(((e.clientX - r.left) / r.width) * 8))), true);
      });

      document.getElementById("atlas-search").addEventListener("input", (e) => { state.atlasQuery = e.target.value; renderAtlas(); });
      document.getElementById("atlas-repo").addEventListener("change", (e) => { state.atlasRepo = e.target.value; renderAtlas(); syncUrlState(); });
      document.getElementById("atlas-kind").addEventListener("change", (e) => { state.atlasKind = e.target.value; renderAtlas(); });
      document.getElementById("btn-atlas-reset").addEventListener("click", () => {
        state.atlasQuery = ""; state.atlasRepo = "all"; state.atlasKind = "all";
        document.getElementById("atlas-search").value = ""; document.getElementById("atlas-repo").value = "all"; document.getElementById("atlas-kind").value = "all";
        renderAtlas();
      });

      window.addEventListener("keydown", (e) => {
        if (e.target && ["INPUT", "SELECT", "TEXTAREA"].includes(e.target.tagName)) {
          if (e.key === "Escape") e.target.blur();
          return;
        }
        if ((e.key === "f" || e.key === "F") && state.tab === "map") {
          e.preventDefault();
          toggleCanvasFullscreen();
        } else if (e.key === "Escape") {
          if (canvasState.isFullscreen) {
            toggleCanvasFullscreen();
          } else if (state.tab === "map" && canvasState.graphId !== "ecosystem") {
            drillIntoGraph("ecosystem");
          }
        } else if (e.key === "/") {
          e.preventDefault();
          if (state.tab === "map") document.getElementById("canvas-node-search").focus();
          else { setTab("atlas"); document.getElementById("atlas-search").focus(); }
        } else if (state.tab === "labs" && e.key >= "1" && e.key <= "8") {
          selectAuralBar(Number(e.key) - 1, true);
        }
      });

      window.addEventListener("resize", () => { if (state.tab === "map") updateMinimapViewport(); });

      const redrawAll = () => {
        renderActiveGraph(false);
        drawQ4Hypercube();
        drawAuralTimeline();
        if (state.scopePaused) drawDspScope();
      };
      darkMedia.addEventListener("change", redrawAll);

      renderQ4Controls();
      selectAuralBar(0, false);
      renderAtlas();
      setTab(state.tab);
      renderActiveGraph(true);
      drawDspScope();
      requestAnimationFrame(animateSignalPackets);
    }

    init();
