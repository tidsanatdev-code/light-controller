litegraph.js 0.7.18 (MIT)
Source: https://cdn.jsdelivr.net/npm/litegraph.js@0.7.18/
Downloaded: 2026-12-09

Files:
- litegraph.min.js  SHA-256 6a6bd1480057107b8dc12b40730b88afb01729ebcbf0555cd67f5a229f381589
  (build/litegraph.min.js, 491365 bytes)
- litegraph.css     SHA-256 565cee8d54e7dfd16295f0ec7b19f910a739c0f42d5263198e3416a38a6006b3
  (css/litegraph.css, 12820 bytes)
- LICENSE-litegraph.txt  SHA-256 1b38cc30fe774bcc77538ab99eb460f4e1c8a47c4fddc6e991ee3b5cc2a96bb9

The files are pinned by version and are served by GET /vendor/{name}.

three.js r187 (0.187.0, MIT) + OrbitControls
Source: https://registry.npmjs.org/three/-/three-0.187.0.tgz
Downloaded: 2026-12-16

Files:
- three-stage.min.js  SHA-256 4ed1009876249eddad6e08d523be15809ffb550408708c8a228319efa9ec2a2e
  (616153 bytes) ES module bundle of the three.js parts the Stage 3D view
  uses plus examples/jsm OrbitControls and the EffectComposer, RenderPass,
  UnrealBloomPass and OutputPass post-processing passes and
  examples/jsm/lighting/LightProbeGridWebGL (bounce light), built with esbuild 0.28.2:
  npx esbuild tools/three_vendor/entry.js --bundle --format=esm --minify --legal-comments=eof --outfile=static/vendor/three-stage.min.js
  (run in a folder with three@0.187.0 installed). Loaded only when 3D view is turned on.
- LICENSE-three.txt  SHA-256 8b378ebe60e2fe500158cb0ac71cb5e8b7d92953c2abcc63a0eb90499653b5bc
