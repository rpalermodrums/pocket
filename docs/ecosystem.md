# Ecosystem & interactive map

> **In brief.** Pocket, [AURAL](aural.md) and [Clasp](clasp.md) anchor a wider,
> seven-part musical ecosystem built around one long-term aim: an
> **ever-evolving, genre-agnostic suite of tools that gives music makers
> superpowers — leveling you up to produce incredible music on a computer while
> staying in flow.** Explore all eight drillable pan/zoom schematics, three
> playable Web Audio studio labs, the 76-component tool/crate/app atlas and the
> seven-pillar technical matrix below.

Read the prose deep dive across **Pocket-Apps**, **Amadeus**, **Barry**,
**Kiln** and **DSP-Lab** in [Companion suites](ecosystem-companions.md), or
download the printable
[8-sheet Landscape Architecture Atlas (PDF)](../assets/musical-ecosystem-architecture-atlas.pdf).

<noscript>
<p><strong>Interactive studio requires JavaScript.</strong> You can still read the complete prose guide in <a href="../ecosystem-companions/">Companion suites</a> or open the printable <a href="../../assets/musical-ecosystem-architecture-atlas.pdf">8-sheet Landscape Architecture Atlas PDF</a>.</p>
</noscript>

<div id="ecosystem-studio" class="eco-studio">
  <div id="live-announcer" class="visually-hidden" aria-live="polite" aria-atomic="true"></div>

  <div class="eco-topbar">
    <div class="eco-topbar-row">
      <div class="eco-brand-group">
        <div class="eco-icon-box" aria-hidden="true">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <path d="M9 18V5l12-2v13" stroke-linecap="round" stroke-linejoin="round"></path>
            <circle cx="6" cy="18" r="3"></circle>
            <circle cx="18" cy="16" r="3"></circle>
          </svg>
        </div>
        <div class="eco-title-group">
          <p class="eco-studio-title">Musical Ecosystem Architecture &amp; Signal Studio</p>
          <p class="eco-studio-sub">8 Drillable Schematics · 110+ Nodes · 155+ Animated Signal Wires · 3 Live Web Audio Labs</p>
        </div>
      </div>

      <div class="eco-audio-bar">
        <button id="btn-audio-toggle" type="button" class="eco-btn eco-btn-emerald">
          <span id="audio-dot" class="eco-dot eco-dot-on" aria-hidden="true"></span>
          <span id="audio-label">Studio Audio: On</span>
        </button>

        <label for="master-volume" class="eco-gain-box">
          <span>Gain</span>
          <input id="master-volume" name="master-volume" type="range" min="0" max="100" value="65" class="eco-range" />
          <span id="volume-readout" class="eco-mono eco-tabular">65%</span>
        </label>

        <button id="btn-play-fanfare" type="button" class="eco-btn eco-btn-amber">
          <span aria-hidden="true">▶</span>
          <span>Play 7-Pillar Chord</span>
        </button>

        <a href="../../assets/musical-ecosystem-architecture-atlas.pdf" class="eco-btn eco-btn-outline">
          <span>8-Sheet PDF Atlas ↓</span>
        </a>
      </div>
    </div>

    <div class="eco-tabbar">
      <div role="tablist" aria-label="Ecosystem Showcase Sections" class="eco-tablist">
        <button type="button" role="tab" id="tab-map" aria-selected="true" aria-controls="panel-map" data-tab="map" class="nav-tab eco-tab is-active">
          1. Interactive Architecture Canvas
        </button>
        <button type="button" role="tab" id="tab-labs" aria-selected="false" aria-controls="panel-labs" data-tab="labs" class="nav-tab eco-tab">
          2. Playable Studio Labs (3)
        </button>
        <button type="button" role="tab" id="tab-atlas" aria-selected="false" aria-controls="panel-atlas" data-tab="atlas" class="nav-tab eco-tab">
          3. Tool, Crate &amp; App Atlas (76)
        </button>
        <button type="button" role="tab" id="tab-matrix" aria-selected="false" aria-controls="panel-matrix" data-tab="matrix" class="nav-tab eco-tab">
          4. Architecture &amp; License Matrix
        </button>
      </div>
      <div class="eco-metrics-strip eco-tabular">
        <span><strong>7</strong>&nbsp;Pillars</span>
        <span>·</span>
        <span><strong>267</strong>&nbsp;MCP Tools</span>
        <span>·</span>
        <span><strong>28</strong>&nbsp;Rust Crates</span>
        <span>·</span>
        <span><strong>&lt;&nbsp;1e-7</strong>&nbsp;C++/Rust Parity</span>
      </div>
    </div>
  </div>

  <!-- TAB 1: INFINITE PAN/ZOOM DRILL-DOWN ARCHITECTURE CANVAS -->
  <section id="panel-map" role="tabpanel" aria-labelledby="tab-map" class="eco-panel">
    <div id="canvas-shell" class="eco-canvas-shell">
      <div class="eco-toolbar-row">
        <div class="eco-pill-row" role="navigation" aria-label="Architecture Graph Drill-Down Switcher">
          <button type="button" data-graph="ecosystem" class="graph-pill eco-pill eco-pill-master is-selected">🌐 Master Ecosystem (22)</button>
          <span class="eco-sep" aria-hidden="true">▸</span>
          <button type="button" data-graph="aural" translate="no" class="graph-pill eco-pill eco-tone-emerald">AURAL</button>
          <button type="button" data-graph="pocket" translate="no" class="graph-pill eco-pill eco-tone-orange">pocket</button>
          <button type="button" data-graph="pocket-apps" translate="no" class="graph-pill eco-pill eco-tone-sky">pocket-apps + Clasp</button>
          <button type="button" data-graph="amadeus" translate="no" class="graph-pill eco-pill eco-tone-violet">amadeus</button>
          <button type="button" data-graph="barry" translate="no" class="graph-pill eco-pill eco-tone-amber">barry</button>
          <button type="button" data-graph="kiln" translate="no" class="graph-pill eco-pill eco-tone-rose">kiln</button>
          <button type="button" data-graph="dsp-lab" translate="no" class="graph-pill eco-pill eco-tone-cyan">dsp-lab</button>
        </div>

        <div class="eco-camera-bar">
          <button id="btn-zoom-out" type="button" aria-label="Zoom Out Canvas" class="eco-btn eco-btn-sm eco-mono">−</button>
          <button id="btn-zoom-reset" type="button" aria-label="Reset Zoom to 100 Percent" class="eco-btn eco-btn-sm eco-mono eco-tabular eco-zoom-readout">100%</button>
          <button id="btn-zoom-in" type="button" aria-label="Zoom In Canvas" class="eco-btn eco-btn-sm eco-mono">+</button>
          <button id="btn-fit-view" type="button" class="eco-btn eco-btn-sm">Fit View</button>
          <button id="btn-toggle-minimap" type="button" aria-pressed="true" class="eco-btn eco-btn-sm">Minimap</button>
          <button id="btn-toggle-pulses" type="button" class="eco-btn eco-btn-sm">Pulses: On</button>
          <button id="btn-fullscreen" type="button" class="eco-btn eco-btn-sm eco-btn-sky">
            <span id="fs-label">Full Screen (F)</span>
          </button>
        </div>
      </div>

      <div class="eco-toolbar-row eco-toolbar-sub">
        <div class="eco-omni-wrap">
          <label for="canvas-node-search" class="visually-hidden">Jump to Any Node Across All 8 Schematics</label>
          <input id="canvas-node-search" name="canvas-node-search" type="search" autocomplete="off" spellcheck="false"
            placeholder="Jump to any of 110+ nodes (Pipette, Q4, Chalk, Clasp)…" class="eco-input" />
          <div id="canvas-search-results" hidden class="eco-omni-dropdown"></div>
        </div>

        <div class="eco-pill-row" role="group" aria-label="Filter Signal Flow Wire Types">
          <span class="eco-muted-label">Wires:</span>
          <button type="button" data-wire="all" class="wire-pill eco-wire-pill is-selected">All</button>
          <button type="button" data-wire="audio" class="wire-pill eco-wire-pill eco-tone-emerald">● Audio / PCM</button>
          <button type="button" data-wire="symbolic" class="wire-pill eco-wire-pill eco-tone-violet">● MIDI / MPE / Score</button>
          <button type="button" data-wire="evidence" class="wire-pill eco-wire-pill eco-tone-orange">● Evidence / SQLite</button>
          <button type="button" data-wire="preset" class="wire-pill eco-wire-pill eco-tone-rose">● Patches / DSP</button>
          <button type="button" data-wire="bridge" class="wire-pill eco-wire-pill eco-tone-sky">● Loopback / DAW</button>
        </div>

        <div class="eco-journey-bar">
          <label for="journey-select" class="visually-hidden">Highlight Guided Signal Journey</label>
          <select id="journey-select" name="journey-select" class="eco-select"></select>
          <button id="btn-step-journey" type="button" class="eco-btn eco-btn-sm eco-btn-amber">
            <span aria-hidden="true">▶</span>
            <span>Trace &amp; Hear</span>
          </button>
        </div>
      </div>

      <div class="canvas-viewport-box eco-viewport-box">
        <div id="canvas-grid-bg" class="eco-grid-bg"></div>

        <div id="canvas-viewport" tabindex="0" role="region"
          aria-label="Interactive Architecture and Signal-Flow Canvas. Drag or use Arrow keys to pan, scroll or press plus and minus to zoom, click any node to inspect, or double-click a repository node to drill into its sub-chart."
          class="eco-canvas-viewport">
          <svg id="arch-svg" class="eco-arch-svg" role="img" aria-label="Ecosystem Architecture Schematic">
            <defs>
              <marker id="arrow-audio" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#10b981"></path>
              </marker>
              <marker id="arrow-symbolic" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#8b5cf6"></path>
              </marker>
              <marker id="arrow-evidence" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#f97316"></path>
              </marker>
              <marker id="arrow-preset" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#f43f5e"></path>
              </marker>
              <marker id="arrow-bridge" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#0ea5e9"></path>
              </marker>
            </defs>
            <g id="world-root">
              <g id="world-zones"></g>
              <g id="world-edges"></g>
              <g id="world-packets"></g>
              <g id="world-nodes"></g>
            </g>
          </svg>
        </div>

        <div class="eco-overlay-topleft">
          <button id="btn-back-master" type="button" hidden class="eco-btn eco-btn-sm eco-overlay-card">← Ecosystem Map</button>
          <div class="eco-overlay-card">
            <div id="graph-overlay-title" class="eco-overlay-title">Master Ecosystem Signal Architecture</div>
            <div id="graph-overlay-sub" class="eco-overlay-sub">Double-click any colored repo node (or click “SUB-CHART ↘”) to drill into its internal schematic.</div>
          </div>
        </div>

        <div id="minimap-box" class="eco-minimap-box">
          <div class="eco-minimap-head">
            <span class="eco-mono">MINIMAP</span>
            <span id="minimap-stats" class="eco-mono eco-tabular">22N · 36E</span>
          </div>
          <svg id="minimap-svg" viewBox="0 0 1880 1120" class="eco-minimap-svg" role="img" aria-label="Canvas Minimap Overview"></svg>
        </div>

        <aside id="canvas-inspector" aria-label="Selected Node and Signal Flow Inspector" class="eco-inspector">
          <div class="eco-inspector-head">
            <span>Node &amp; Port Inspector</span>
            <button id="btn-close-inspector" type="button" aria-label="Collapse Node Inspector Panel" class="eco-btn eco-btn-xs">Hide</button>
          </div>
          <div id="canvas-inspector-body" class="eco-inspector-body"></div>
        </aside>

        <button id="btn-open-inspector" type="button" hidden class="eco-btn eco-btn-sm eco-open-inspector">Inspector ◂</button>
      </div>

      <div class="eco-canvas-footer">
        <div class="eco-hint-list">
          <span><strong>Drag / Arrows:</strong> Pan</span>
          <span>·</span>
          <span><strong>Scroll / Pinch / + −:</strong> Cursor Zoom</span>
          <span>·</span>
          <span><strong>Click Node or Wire:</strong> Inspect Ports &amp; Payloads</span>
          <span>·</span>
          <span><strong>Double-Click Repo:</strong> Drill Into Sub-Chart</span>
        </div>
        <div class="eco-mono eco-tabular">
          <kbd class="eco-kbd">F</kbd> Full Screen · <kbd class="eco-kbd">Esc</kbd> Up / Exit
        </div>
      </div>
    </div>
  </section>

  <!-- TAB 2: PLAYABLE STUDIO LABS -->
  <section id="panel-labs" role="tabpanel" aria-labelledby="tab-labs" hidden class="eco-panel">
    <div class="eco-grid-2">
      <!-- LAB A -->
      <div class="eco-card">
        <div class="eco-card-head">
          <div>
            <span class="eco-badge eco-tone-amber">Lab A · Symbolic Theory &amp; Jazz Geometry</span>
            <h3 class="eco-card-title">Barry Harris Q₄ Hypercube × Amadeus SL₂(ℤ) Pitch Lattice</h3>
            <p class="eco-card-desc">Fix one of the three parent diminished sevenths and lower any subset of its four voices by a half-step to traverse all 16 interleaved chords while inspecting Amadeus’s exact integer coordinates.</p>
          </div>
          <button id="btn-q4-play" type="button" class="eco-btn eco-btn-amber">▶ Play Drop-2 Voicing</button>
        </div>

        <div class="eco-lab-controls">
          <div class="eco-pill-row" role="group" aria-label="Select Parent Diminished 7th">
            <span class="eco-muted-label">Parent:</span>
            <button type="button" data-parent="0" class="q4-parent-btn eco-pill eco-mono">D₀ (C·E♭·G♭·A)</button>
            <button type="button" data-parent="1" class="q4-parent-btn eco-pill eco-mono">D₁ (D♭·E·G·B♭)</button>
            <button type="button" data-parent="2" class="q4-parent-btn eco-pill eco-mono">D₂ (D·F·A♭·B)</button>
          </div>
          <label for="q4-monk-toggle" class="eco-check-label">
            <input id="q4-monk-toggle" name="q4-monk-toggle" type="checkbox" />
            <span>Monk “Retained Borrow” Rub</span>
          </label>
        </div>

        <div class="eco-pill-row">
          <span class="eco-muted-label">Archetypes:</span>
          <button type="button" data-bits="0,0,0,0" class="q4-preset eco-btn eco-btn-xs">Weight 0 · Parent dim7</button>
          <button type="button" data-bits="1,0,0,0" class="q4-preset eco-btn eco-btn-xs">Weight 1 · “Four Brothers” Dom7</button>
          <button type="button" data-bits="1,1,0,0" class="q4-preset eco-btn eco-btn-xs">Weight 2 · Tonic Maj6 / min7</button>
          <button type="button" data-bits="1,0,1,0" class="q4-preset eco-btn eco-btn-xs">Weight 2 · Tritone Dom7♭5</button>
          <button type="button" data-bits="0,1,1,1" class="q4-preset eco-btn eco-btn-xs">Weight 3 · Important Minor m6</button>
        </div>

        <div class="eco-q4-split">
          <div id="q4-voice-toggles" class="eco-voice-grid"></div>
          <div class="eco-canvas-frame">
            <canvas id="q4-canvas" width="280" height="176" class="eco-lab-canvas" role="img" aria-label="16-vertex Q4 Diminished Hypercube projection showing active Hamming weight layer"></canvas>
          </div>
        </div>

        <div id="q4-readout" class="eco-readout-box"></div>
      </div>

      <!-- LAB B -->
      <div class="eco-card">
        <div class="eco-card-head">
          <div>
            <span class="eco-badge eco-tone-rose">Lab B · Zero-Sample Physical Modeling &amp; Real-Time DSP</span>
            <h3 class="eco-card-title">Kiln × DSP-Lab Engine Audition &amp; 5-Band Perceptual Scope</h3>
            <p class="eco-card-desc">Trigger Web Audio physical, modal, formant and ZDF ladder models inspired by Kiln’s zero-sample engines and DSP-Lab’s real-time stages, with live 5-band spectral metrics.</p>
          </div>
          <button id="btn-scope-pause" type="button" class="eco-btn eco-btn-sm">Pause Scope</button>
        </div>

        <div class="eco-synth-row">
          <div class="eco-synth-select-wrap">
            <label for="synth-engine-select" class="eco-field-label">Zero-Sample Engine / DSP Topology</label>
            <select id="synth-engine-select" name="synth-engine-select" class="eco-select eco-w-full">
              <option value="velocity_rhodes">kiln :: velocity_rhodes — Felt Whisper (pp) → 7:1 Bell (mf) → Pickup Bark (ff)</option>
              <option value="vocal_pad">kiln :: vocal_pad — Glottal + Pre-Formant Breath (“ahh” → “ohh” → “uhh”)</option>
              <option value="hand_drums">kiln :: hand_drums — 78 Hz Helmholtz Djembe Bass &amp; Whip-Crack Conga Slap</option>
              <option value="foley_morph">kiln :: foley_morph — Clockwork Kalimba → Glass Harp → Cathedral Cloud</option>
              <option value="techno_kick">kiln :: techno_kick — Berghain F1 (43.65 Hz) Phase-Locked Sub Rumble</option>
              <option value="unison_ladder">dsp-lab :: PolySynth — 7-Voice Detuned Saw + 24 dB ZDF Moog Ladder</option>
              <option value="karplus_wdf">dsp-lab :: KarplusStrong + WdfDiodeClipper — Plucked String Waveguide</option>
            </select>
          </div>
          <div class="eco-vel-group">
            <button type="button" data-vel="0.24" class="vel-strike eco-btn eco-mono" aria-label="Trigger soft pianissimo velocity">pp</button>
            <button type="button" data-vel="0.62" class="vel-strike eco-btn eco-mono" aria-label="Trigger medium mezzo-forte velocity">mf</button>
            <button type="button" data-vel="0.96" class="vel-strike eco-btn eco-btn-rose eco-mono" aria-label="Trigger hard fortissimo velocity">ff</button>
          </div>
        </div>

        <div class="eco-sliders-grid">
          <label for="ctrl-morph" class="eco-slider-label">
            <span class="eco-slider-top"><span>Macro / Vowel / Cutoff</span><span id="val-morph" class="eco-mono eco-tabular">0.58</span></span>
            <input id="ctrl-morph" name="ctrl-morph" type="range" min="5" max="100" value="58" class="eco-range eco-w-full" />
          </label>
          <label for="ctrl-drive" class="eco-slider-label">
            <span class="eco-slider-top"><span>Tube / WDF Drive</span><span id="val-drive" class="eco-mono eco-tabular">0.42</span></span>
            <input id="ctrl-drive" name="ctrl-drive" type="range" min="0" max="100" value="42" class="eco-range eco-w-full" />
          </label>
          <label for="ctrl-space" class="eco-slider-label">
            <span class="eco-slider-top"><span>Decay / Room Tail</span><span id="val-space" class="eco-mono eco-tabular">0.50</span></span>
            <input id="ctrl-space" name="ctrl-space" type="range" min="10" max="100" value="50" class="eco-range eco-w-full" />
          </label>
        </div>

        <div class="eco-canvas-frame">
          <canvas id="dsp-canvas" width="560" height="170" class="eco-lab-canvas" role="img" aria-label="Real-time oscilloscope waveform and 5-band spectrum analyzer"></canvas>
        </div>

        <div class="eco-stat-grid eco-tabular">
          <div class="eco-stat-card">
            <div class="eco-stat-label">Measured Peak (Web Audio)</div>
            <div id="metric-attack" class="eco-stat-val eco-mono">Idle</div>
          </div>
          <div class="eco-stat-card">
            <div class="eco-stat-label">Measured FFT Centroid</div>
            <div id="metric-centroid" class="eco-stat-val eco-mono">Idle</div>
          </div>
          <div class="eco-stat-card">
            <div class="eco-stat-label">Selected Topology</div>
            <div id="metric-corr" class="eco-stat-val eco-mono eco-text-emerald">velocity_rhodes</div>
          </div>
          <div class="eco-stat-card">
            <div class="eco-stat-label">Preview Runtime</div>
            <div class="eco-stat-val eco-mono eco-text-cyan">Illustrative Web Audio</div>
          </div>
        </div>
      </div>
    </div>

    <!-- LAB C -->
    <div class="eco-card">
      <div class="eco-card-head">
        <div>
          <span class="eco-badge eco-tone-emerald">Lab C · Layer 1 AURAL Evidence &amp; Layer 4 AURAL Lens Simulation</span>
          <h3 class="eco-card-title">Portable <code translate="no">.aural</code> Four-Basis SQLite Timeline &amp; Explicit Multi-Clock Inspector</h3>
          <p class="eco-card-desc">Toggle the four separated evidence basis layers and click any bar on the timeline (or press keys <kbd class="eco-kbd">1</kbd>–<kbd class="eco-kbd">8</kbd>) to audition the passage and inspect exact integer frames alongside rational quarter notes.</p>
        </div>
        <div class="eco-pill-row" role="group" aria-label="Toggle AURAL Evidence Basis Layers">
          <button type="button" data-basis="measurement" aria-pressed="true" class="basis-btn eco-wire-pill eco-tone-emerald">● measurement</button>
          <button type="button" data-basis="hypothesis" aria-pressed="true" class="basis-btn eco-wire-pill eco-tone-amber">◆ hypothesis (auto_edit: false)</button>
          <button type="button" data-basis="authored" aria-pressed="true" class="basis-btn eco-wire-pill eco-tone-violet">■ authored</button>
          <button type="button" data-basis="listener" aria-pressed="true" class="basis-btn eco-wire-pill eco-tone-cyan">▲ listener (human)</button>
        </div>
      </div>

      <div class="eco-pill-row" role="group" aria-label="Select Recording Bar 1 through 8">
        <span class="eco-muted-label">Seek Bar:</span>
        <button type="button" data-bar="0" class="aural-bar-btn eco-pill eco-mono eco-tabular">Bar 1 · E♭m9</button>
        <button type="button" data-bar="1" class="aural-bar-btn eco-pill eco-mono eco-tabular">Bar 2 · A♭13</button>
        <button type="button" data-bar="2" class="aural-bar-btn eco-pill eco-mono eco-tabular">Bar 3 · D♭maj9</button>
        <button type="button" data-bar="3" class="aural-bar-btn eco-pill eco-mono eco-tabular">Bar 4 · B♭7alt</button>
        <button type="button" data-bar="4" class="aural-bar-btn eco-pill eco-mono eco-tabular">Bar 5 · E♭m9 (Drop)</button>
        <button type="button" data-bar="5" class="aural-bar-btn eco-pill eco-mono eco-tabular">Bar 6 · Fø7–B♭7♭9</button>
        <button type="button" data-bar="6" class="aural-bar-btn eco-pill eco-mono eco-tabular">Bar 7 · G♭maj7#11</button>
        <button type="button" data-bar="7" class="aural-bar-btn eco-pill eco-mono eco-tabular">Bar 8 · Cø7–F7alt</button>
      </div>

      <div class="eco-canvas-frame">
        <canvas id="aural-canvas" width="980" height="188" class="eco-aural-canvas" role="img" aria-label="AURAL 8-bar evidence timeline"></canvas>
      </div>

      <div id="aural-inspector" class="eco-aural-inspector"></div>
    </div>
  </section>

  <!-- TAB 3: COMPLETE TOOL, CRATE & APP ATLAS -->
  <section id="panel-atlas" role="tabpanel" aria-labelledby="tab-atlas" hidden class="eco-panel">
    <div class="eco-card">
      <div class="eco-card-head">
        <div>
          <h3 class="eco-card-title">Complete Tool, Crate, Micro-App &amp; Engine Atlas</h3>
          <p class="eco-card-desc">Every named Pocket provider suite, AURAL module, Clasp micro-app, Amadeus/Barry Rust crate &amp; web studio, Kiln synthesis engine and DSP-Lab target.</p>
        </div>
        <div id="atlas-count" class="eco-mono eco-tabular eco-muted-label">76 of 76 items</div>
      </div>

      <div class="eco-atlas-filters">
        <div class="eco-atlas-search-col">
          <label for="atlas-search" class="visually-hidden">Search Tools, Crates, Apps, and Schemas</label>
          <input id="atlas-search" name="atlas-search" type="search" autocomplete="off" spellcheck="false"
            placeholder="Search 76 tools, crates, apps, schemas, or CLI commands (press /)…" class="eco-input eco-w-full" />
        </div>
        <div>
          <label for="atlas-repo" class="visually-hidden">Filter by Repository</label>
          <select id="atlas-repo" name="atlas-repo" class="eco-select eco-w-full">
            <option value="all">All 7 Pillars (76)</option>
            <option value="aural">AURAL · Layer 1 SQLite</option>
            <option value="pocket">pocket · Layer 2 Toolkit</option>
            <option value="pocket-apps">pocket-apps &amp; Clasp · L3/L4</option>
            <option value="amadeus">amadeus · Algebraic Core</option>
            <option value="barry">barry · Barry Harris Jazz</option>
            <option value="kiln">kiln · Zero-Sample Synth Lab</option>
            <option value="dsp-lab">dsp-lab · Real-Time C++/Rust</option>
          </select>
        </div>
        <div>
          <label for="atlas-kind" class="visually-hidden">Filter by Component Kind</label>
          <select id="atlas-kind" name="atlas-kind" class="eco-select eco-w-full">
            <option value="all">All Component Kinds</option>
            <option value="Provider Suite">Provider / CLI / MCP Tool</option>
            <option value="Web Studio">Browser App / Studio</option>
            <option value="Rust Crate">Rust / C++ Core Crate</option>
            <option value="Synth Engine">Physical / DSP Synth Engine</option>
            <option value="DAW & Plugin">DAW Plugin / Live Bridge</option>
          </select>
        </div>
      </div>
    </div>

    <div id="atlas-grid" class="eco-atlas-grid"></div>

    <div id="atlas-empty" hidden class="eco-card eco-empty-box">
      <p><strong>No ecosystem components matched your filter.</strong></p>
      <p class="eco-card-desc">Try clearing the search query or switching back to “All 7 Pillars”.</p>
      <button id="btn-atlas-reset" type="button" class="eco-btn">Reset Atlas Filters</button>
    </div>
  </section>

  <!-- TAB 4: ARCHITECTURE, DIVERGENCE & LICENSE MATRIX -->
  <section id="panel-matrix" role="tabpanel" aria-labelledby="tab-matrix" hidden class="eco-panel">
    <div class="eco-card">
      <div>
        <h3 class="eco-card-title">Master 7-Repository Technical Matrix</h3>
        <p class="eco-card-desc">How time, identity, audio synthesis, agent/UI surfaces and licensing are partitioned cleanly across the entire suite.</p>
      </div>
      <div class="eco-table-wrap">
        <table class="eco-matrix-table">
          <thead>
            <tr>
              <th scope="col">Project</th>
              <th scope="col">Time &amp; Pitch Coordinates</th>
              <th scope="col">Audio &amp; DSP Stance</th>
              <th scope="col">Interfaces &amp; Targets</th>
              <th scope="col">License &amp; Coupling</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td class="eco-text-emerald" translate="no"><strong>AURAL</strong></td>
              <td>Half-open integer frames <code>[start_frame, end_frame)</code> pinned to file SHA-256</td>
              <td>Read-only 5-band FFT, BS.1770-4 LUFS, split-register CQT jazz chroma, grid stability, overlap flams &amp; Chalk clocks</td>
              <td>SQLite (<code>.aural</code>), <strong>40+ providers</strong>, <code>aural_contrast</code>, <code>aural-lens</code> v0.2</td>
              <td class="eco-mono">AGPL-3.0 + Apache-2.0</td>
            </tr>
            <tr>
              <td class="eco-text-orange" translate="no"><strong>pocket</strong></td>
              <td>Explicit multi-clock: frames, seconds, rational <code>arrangement_qn {n,d}</code>, onset/pulse/bar_one</td>
              <td>Zero implicit DSP; <strong>Chalk</strong> multi-stem VQT/ONNX transcription; 4-gate ALS, 5-axis render &amp; delivery checks; DOUBLE Rhodes WAV</td>
              <td>Python, CLI, <code>pocket-mcp</code> (<strong>236 tools</strong> / 176 caps), <code>pocket clasp</code>, Live 12 &amp; Serato</td>
              <td class="eco-mono">AGPL-3.0 + Apache-2.0 (your music exempt)</td>
            </tr>
            <tr>
              <td class="eco-text-sky" translate="no"><strong>pocket-apps</strong></td>
              <td>Zoomable multi-lane integer frames &amp; rational QN sequencers in 2D canvas workbenches</td>
              <td>HTTP <code>206</code> synced A/B Web Audio decks, real-time FFT overlays &amp; 16 choke-group pads</td>
              <td>8 zero-build ES Module studio workbenches over <code>127.0.0.1</code> <code>pocket clasp</code></td>
              <td class="eco-mono">MIT (loopback boundary only)</td>
            </tr>
            <tr>
              <td class="eco-text-violet" translate="no"><strong>amadeus v1.0</strong></td>
              <td>4-byte <code>SL₂(ℤ)</code> + <code>i128 Rational</code>, <code>5..128</code>-EDO MOS/CPS &amp; <code>Score</code> v2 DOM</td>
              <td><code>49.8 KB</code> 6-bus 32-voice WASM <code>AudioWorklet</code>, <code>amadeus-ml</code> WAV→Score &amp; <code>MTS-ESP</code></td>
              <td><strong>16 Rust crates</strong>, <strong>10 MCP tools</strong>, 32-work 4-century corpus, PyO3/TS SDKs, 60fps CLAP/VST3</td>
              <td class="eco-mono">MIT OR Apache-2.0 (0 deps on Pocket)</td>
            </tr>
            <tr>
              <td class="eco-text-amber" translate="no"><strong>barry v1.0</strong></td>
              <td><code>SL₂(ℤ)</code> + 48-vertex <code>Q₄</code> hypercube, Bipolar Monk X-Ray &amp; 6 Scales of Chords</td>
              <td>Sub-0.5ms/bar 6-Stem Mixer, CQT Mic Voicing X-Ray, <code>&lt;2 KB/s</code> WebRTC MIDI 2.0 Jam Room</td>
              <td><strong>12 Rust crates</strong>, <strong>10 MCP tools</strong>, <code>barry-ml</code>, <strong>16 PWA studios</strong>, <code>@barry-jazz/strudel</code>, Tauri v2</td>
              <td class="eco-mono">MIT OR Apache-2.0 (1-way → amadeus)</td>
            </tr>
            <tr>
              <td class="eco-text-rose" translate="no"><strong>kiln v0.5</strong></td>
              <td>48 kHz waveguides/membranes + normalized <code>PatchSpec [0,1]ᴰ</code> &amp; SMF MIDI stems</td>
              <td><strong>11 zero-sample physical engines</strong>, 5-stem mix critic, CMA-ES patch match &amp; <code>&lt;3 ms</code> <code>AudioWorklet</code></td>
              <td>Native Rust <code>KilnSynth.clap/.vst3</code>, Vital↔Serum2 translate, <code>.sfz</code> v2 baker, <strong>11 MCP tools</strong>, <code>kiln serve</code></td>
              <td class="eco-mono">MIT (VST host isolated)</td>
            </tr>
            <tr>
              <td class="eco-text-cyan" translate="no"><strong>dsp-lab W7</strong></td>
              <td>Dual-clock <code>hardware_frames</code> + integer rational <code>arrangement_milli_qn</code> (Gate E9) &amp; Ch-MPE</td>
              <td><code>&lt;1e-7</code> C++20/Rust Ch-MPE synth, 8×8 FDN FX, 16-zone sampler, Kaiser Sinc/PVoc &amp; BS.1770-4</td>
              <td>CoreAudio, Rust <code>cpal</code>, JUCE 8, <code>dsplab_reference/v1</code>, Gates <code>E3–E9</code>, SAB Worklet &amp; Clasp Bench</td>
              <td class="eco-mono">Zero-dep cores (RTSan + rt_no_alloc)</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <div class="eco-grid-2">
      <div class="eco-card">
        <span class="eco-badge eco-tone-violet">Intentional Comparative Divergence</span>
        <h3 class="eco-card-title">Why Both Pocket Harmony &amp; Amadeus/Barry Exist</h3>
        <ul class="eco-bullet-list">
          <li><strong>Neutral Evidence vs. Stylistic Doctrine:</strong> <code translate="no">pocket</code> (<code>harmony_voicing_propose</code> + <code>harmony-bench</code>) sets <code>winner_selected: false</code> across its four deterministic profiles, reporting pure L1 semitone geometry and requiring an attributed human listening report (<code>pocket.practice-feedback/v2</code>). Conversely, <code translate="no">barry</code> encodes proved Barry Harris <code>Q₄</code> sixth-diminished geometry, Monk borrows and movement-first improvisation studios.</li>
          <li><strong>Schema-First JSON vs. Algebraic 4-Byte Lattice:</strong> <code translate="no">pocket</code> represents pitch via Draft 2020-12 JSON-validated <code>{step, alter, octave}</code> records tailored for agent/MCP contracts; <code translate="no">amadeus</code> uses 4-byte <code>SL₂(ℤ)</code> <code>(fifths, octaves)</code> Rust structs for <code>O(1)</code> group arithmetic across WASM and real-time DAW MIDI-FX plugins.</li>
          <li><strong>Dual-Lens Synthesis:</strong> Because both speak Standard MIDI, MusicXML 4.0 and WAV, <code translate="no">barry</code> and <code translate="no">amadeus</code> work can be audited inside <code translate="no">AURAL</code> and <code translate="no">Pocket</code> without a single shared line of code.</li>
        </ul>
      </div>

      <div class="eco-card">
        <span class="eco-badge eco-tone-cyan">Three Complementary Tiers of Signal Processing</span>
        <h3 class="eco-card-title">How DSP-Lab, Kiln &amp; Pocket DSP Divide the Audio Stack</h3>
        <ul class="eco-bullet-list">
          <li><strong>Tier 1 · Hard Real-Time Audio Threads (<code translate="no">dsp-lab</code>):</strong> Zero heap allocations, wait-free <code>SpscRingBuffer</code>/<code>TripleBuffer</code>, Clang RTSan gates, SIMD PolyBLEP unison, ZDF Moog ladders, WDF diode clippers and MPE per-note expression at <code>&lt;1e-7</code> C++20/Rust parity.</li>
          <li><strong>Tier 2 · Closed-Loop Zero-Sample Instrument Design (<code translate="no">kiln</code>):</strong> Physical exciters, damped modal banks, Helmholtz cavities, animated vowel formants, phase-locked club sub-kicks, <code>.vital</code> preset export and Multi-Resolution STFT self-critique (<code>kiln eval</code> + <code>kiln match</code>).</li>
          <li><strong>Tier 3 · Provenance-Sealed Recording Transforms (<code translate="no">pocket</code> + <code translate="no">stem-bench</code>):</strong> Non-overwriting zero-phase Butterworth Mid/Side carving, 28-bit <code>libsoxr</code> resampling, <code>librubberband</code> formant-preserving warps and isolated offline SAM Audio stems pinned to SHA-256 receipts.</li>
        </ul>
      </div>
    </div>
  </section>
</div>
