# Effect authoring guide

JR-Bar effects are semantic, finite, and data-driven. An effect communicates a bounded meaning on one or more approved surfaces. It does not execute code, inspect provider content, bypass display policy, or own hardware writes. The authoring path is `effect_registry` -> semantic router -> finite policy -> runtime surface.

## Define an effect in the registry

`src/jrbar/effect_registry.py` owns the immutable metadata model. `EffectDefinition` requires an identifier, label, description, meaning, at least one unique surface, and a positive version. `safety` is `safe`, `attention`, or `critical`; `energy` is `low`, `medium`, or `high`. Parameters are typed `EffectParameter` values, normalized in declaration order. Supported types are boolean, integer, number, choice, color, and palette.

Use the public APIs `get_effect`, `list_effects`, `normalize_effect_parameters`, `reduced_motion_effect`, and `provider_animation_effects`. Built-ins include `none`, `pulse`, `rainbow`, `alert`, and `notification`, plus the provider animation catalog. Built-in definitions declare surfaces such as `status_bar`, `screen_bar`, `sidepulse_pro`, `sidepulse_dot`, `glance_light`, and `settings_preview`; a router or renderer must not assume every effect works everywhere.

```python
from jrbar.effect_registry import EffectDefinition, EffectParameter

steady = EffectDefinition(
    identifier="steady-example",
    label="Steady Example",
    description="A static example presentation.",
    meaning="example state",
    surfaces=("status_bar", "settings_preview"),
    reduce_motion_fallback="none",
    parameter_metadata=(
        EffectParameter("color", "color", "#FFFFFF", "Display color."),
    ),
)
```

The constructor validates parameter names, bounds, choices, palettes, and fallback metadata. `EffectRegistry` rejects conflicting identifiers. For a local extension, build a new `EffectRegistry` containing the existing definitions and the new immutable definition. Do not mutate `EFFECT_REGISTRY` at runtime.

## Semantic routing is the authority

`src/jrbar/semantic_effect_router.py` converts content-free `SemanticEffectCandidate` values into one `SemanticEffectSelection`. Candidate keys are opaque and bounded; sequence numbers break ties. The fixed priority is ASK, FAILURE, NOTIFICATION, HANDOFF, WORK, COMPLETION, RECOVERY, ENVIRONMENT, IDLE.

`route_semantic_effects()` applies display admission, courtesy suppression, the `SemanticEffectMap`, registry lookup, Reduce Motion fallback, and destination filtering. The result records the winner and typed suppression reasons. Missing effects and unsupported surfaces suppress that candidate and allow a later candidate to win. ASK and FAILURE are urgent and cannot be replaced by Scene-specific assignments. The router performs no rendering, settings access, timing, notifications, or device I/O.

```python
selection = route_semantic_effects(
    (SemanticEffectCandidate("agent-7", SemanticEventKind.ASK, sequence=12),),
    display_admission=DisplayAdmission.ALL,
    reduce_motion=False,
)
# selection.registry_effect_identifier == "alert"
```

A new semantic meaning requires a reviewed change to `SemanticEventKind`, priority, default map, and tests. Do not encode provider names or prompt text in a semantic candidate.

## Finite motion policy

`src/jrbar/finite_effect_policy.py` is the execution contract for timed motion. Call `plan_one_shot_intro`, `plan_finite_loop`, or `plan_finite_effect`. An unbounded `RepeatStep(count=None)` is never preserved. Repetitions are clamped to `MAX_FINITE_REPETITIONS` and the duration budget, and a cycle that would exceed 2 Hz receives a dark rest so `effective_hz <= 2.0`.

Reduce Motion is applied before motion planning and returns a static fallback plan with `FiniteEffectDecision.STATIC_SUBSTITUTE` and `StaticSubstitutionReason.REDUCE_MOTION`. No timed intro or loop may leak through. A plan that cannot fit one complete cycle also becomes a static fallback. The policy is pure; the runtime still sends the resulting animation through the existing writer and device validation gates.

## What the temporal-safety compiler allows (and what it stops)

`src/jrbar/presentation_compiler.py` is the mandatory gate on every visible
program. Until 2026-09-10 it reasoned about cadence from the *text* of a
program: any assignment written without a duration inside a loop was stretched
to a 250 ms floor, and any per-LED colour change was treated as a flash. That
is a good rule for a bar that blinks and a bad one for a bar that moves, and it
is why the sweeps in this product read as rows of separate blinks rather than
as travelling light.

The rule is now the accessibility one, and it is **measured, not inferred**.
`src/jrbar/flash_analysis.py` renders the compiled loop in pure Python and
counts *general flashes* as WCAG 2.2 SC 2.3.1 and ISO 9241-391 define them. A
flash is a pair of opposing changes in relative luminance that

- moves at least **10%** of relative luminance (`FLASH_LUMINANCE_DELTA`) out of
  a state darker than **0.80** (`FLASH_DARK_CEILING`),
- on at least **25%** of the LEDs at once (`FLASH_AREA_FRACTION`, the area rule),
- with at least **20%** Michelson contrast on the strip's mean luminance
  (`FLASH_CONTRAST`).

All three have to hold, and that is what separates flashing from motion:

| Written | Verdict | Why |
| --- | --- | --- |
| `#FFFFFF 60ms none` / `off 60ms none`, looped | slowed | the whole field reverses, 8 times a second |
| a head stepping one LED every 60 ms | untouched | one or two LEDs are lit at a time, so the *field* never reverses |
| `roll-right 800ms linear` | untouched, always | a roll repaints nothing: it slides the arrangement one full wraparound and leaves it where it began |
| `#FF0000 200ms pulse`, looped | slowed to 1 Hz | saturated red keeps the stricter limit |

Concretely:

1. **A per-LED paint keeps its phase.** `0:#00E5FF 480ms pulse 120ms` is
   spatial motion; the compiler no longer applies a phase floor to indexed
   segments at all. Stagger as finely as the firmware's 17 ms frame allows.
2. **A field-wide paint still gets a phase floor** when it was written without
   a duration inside a loop, because an untimed whole-bar or colour-list paint
   is a strobe frame.
3. **The compiled loop's measured flash rate must be at or under
   `MAX_PRESENTATION_HZ` (2 Hz), or `MAX_SATURATED_RED_HZ` (1 Hz) whenever
   saturated red is on screen.** A loop that flashes faster is slowed by a
   whole-number factor. Whole-number scaling is deliberate: multiplying every
   duration and delay by the same integer divides the flash rate by exactly
   that integer and leaves every overlap and stagger intact, where rounding
   phases individually collapses a stagger into unison -- a strip flashing in
   unison being the thing this prevents.
4. **The loop is never shorter than `MIN_PRESENTATION_CYCLE_MS` (500 ms).**
5. **Nothing is refused for being lively; it is slowed.** A refusal leaves the
   strip frozen on whatever it was showing, which is worse than a slower
   version of what the author asked for. Only an unparseable or
   firmware-invalid program falls back to `off`.

The bar an author has to clear is therefore about the *field*, not the pixels:
if most of the strip gets brighter and darker again more than twice a second,
it will be slowed; if light merely moves, it will not be touched.

The Screen Bar plays its program through a Swift copy of this gate
(`app/Sources/JRBarLEDS/LEDSPresentationCompiler.swift` and
`LEDSFlashAnalysis.swift`), because Effect Studio and the offline file feed
reach it with no daemon in between. The copy is held to the Python gate by
fixtures, not by hand. `app/scripts/gen_leds_fixtures.py` writes `compiler.json`
and `flash.json` from the functions above, `tests/test_leds_fixtures_match_reference.py`
fails when either one is stale, and `cd app && swift test --filter JRBarLEDSTests`
(`CompilerTests` and `FlashAnalysisTests`) checks the port against them, number
for number. Change the Python gate, regenerate with
`.venv/bin/python app/scripts/gen_leds_fixtures.py --compiler-only`, and port the
change until the Swift suites pass.

### How bright the strip really is

The strip drives each channel at the colour byte times `brightness N`, so a
dim colour under a low brightness reaches the LEDs at a few codes out of 255.
At one or two codes the green die's extra efficiency decides the hue, and
whatever you painted reads as a faint green. When a Working, Ask, Done or Failed
program is written to a strip, JR-Bar raises `brightness` (and only
`brightness`, so your colour ratios stay exact) until the brightest channel
emits at least 12 codes; an idle whisper is held at 3, the lowest level that
still has a hue. `brightness 0` is never touched. The Screen Bar is not
affected, and neither is a linked Dot.

### Writing a shape that stays smooth

`src/jrbar/motion_shapes.py` holds the geometry every JR-Bar animation is
built from, and its header records the firmware behaviour each shape depends
on -- all of it measured against `jrbar/resources/sdled.wasm` rather than read
off `LEDS_FORMAT.md`. The three that catch people out:

- **A line lasts the longest `delay + duration` on it.** A per-LED bump cannot
  outlive its own line, so a sweep made only of `pulse` segments must go dark
  before its line can end. That is why `bounce()` ends its far LED on a
  *rise* and opens the next line already at the crest.
- **Only one segment per LED survives on a line.** The firmware keeps the last
  assignment and drops the earlier ones outright. Two beats for one LED need
  two lines; a heartbeat written as two segments on one line plays its second
  beat only.
- **`roll` interpolates continuously between the shifted states.** A painted
  head-and-tail profile plus `roll-right D linear` is the only travelling
  shape with no seam anywhere, and it costs about a quarter of the bytes of
  the staggered-pulse equivalent.

- **A loop that starts with an ease to rest blinks.** `repeat` goes back to
  the first line, so an opening `off 160ms` line plays on every lap. Name
  where each LED goes on every line and lead the last picture into the first
  (`light_frames.closed_loop`).
- **Even in light is not even to the eye.** `cosine` from dark spends 60% of
  its time in the bright half. `light_frames.rise` and `fall` split the fade
  so half the time is half the seen brightness.
- **Motion with weight goes through `light_physics.fit`.** Write the motion
  as a function of time. `fit` picks the few pictures that stay closest to it
  within the lines and bytes. The same inputs must give the same bytes, so
  take a seed as an argument and never read a clock or a random source.
- **Give the Dot its own idea.** Two LEDs cannot show travel. Look at the
  `dot_` drawings in `light_frames` before you shrink eight lights to two.

Render any new shape through `scripts/review_effects.py`, which samples every
effect and built-in program through the real firmware at 60 Hz and writes both
a strip-timeline PNG (rows = time, columns = LEDs) and a metrics table: max
per-LED luminance jump per frame, measured flash rate, cycle length, bytes and
lines. A sweep looks like a diagonal in the PNG and a blink looks like
stripes; look at the picture before believing the numbers.

## Packs, history, and runtime ownership

`src/jrbar/effect_packs.py` accepts only bounded JSON data. `validate_pack()` migrates version 1 to `CURRENT_PACK_VERSION` 2, requires `safety.data_only: true`, `safety.network: false`, and accessibility support for reduced motion and high contrast. `_reject_code()` rejects executable keys and code-like markers. `effect_definitions_from_pack()` namespaces IDs as `pack:<pack_id>:<effect_id>` and validates local fallbacks. `registry_with_pack()` returns a new registry and rejects collisions. `preview_pack()` is safe UI metadata; `export_pack()` emits canonical JSON.

Community packs may include one optional pack-level `license` object with a
bounded SPDX identifier, human-readable label, and optional absolute HTTP or
HTTPS source and attribution URLs. Licensing facts survive canonical export
and import planning. `project_gallery_pack()` and `build_gallery_index()`
derive a deterministic, immutable gallery index from validated manifests;
they do not create a network store, execute code, or mutate the registry.

Never treat a pack as an importable plugin. Pack parameters are metadata until a reviewed renderer understands them. A pack fallback must refer to another effect in the same pack. Preserve the original source and attribution URLs when redistributing a licensed pack, and do not infer permission from a missing license object.

`src/jrbar/effect_history.py` records what JR-Bar attempted to present, where, and the bounded policy outcome. `EffectEvent` has a product-owned effect ID, semantic category, surface, outcome, optional closed suppression reason, and optional acknowledgement source. `record_effect_event`, `record_effect_events`, `mark_effect_history_seen`, and `project_effect_history` preserve bounded, content-free history. It stores no prompt, transcript, session identity, path, URL, or navigation target. Use the effect history store/runtime for persistence and scheduling, not the pure router or registry.

The runtime owner composes routing, finite planning, admission and power policy, and the surface writer. Keep hardware writes, timers, notifications, and persistence outside registry, router, and policy modules. A settings preview is not proof that a physical device accepted a frame.

## Settings preview and accessibility

`src/jrbar/effect_studio.py` provides pure UI projections and explicit preview plans. It bounds search text, synthetic scenarios, timeline duration, assignment targets, source age, effect expiration, and physical preview duration. `plan_preview()` requires a registered effect and a typed preview session. Physical preview is at most 30 seconds and returns `CONSENT_REQUIRED` unless exact consent is supplied, with release triggers for close, sleep, app termination, and error.

## Safe extension workflow

1. State the semantic meaning, safety level, energy cost, supported surfaces, and static fallback before writing animation code.
2. Add a typed `EffectDefinition` with bounded parameters and a valid `reduce_motion_fallback`. Confirm the fallback is registered and has the needed surface.
3. Add the effect to the semantic map only if the meaning is appropriate. Preserve urgent ASK and FAILURE overrides.
4. Route a candidate through `route_semantic_effects()`, then pass the selected effect to finite planning. Never let a renderer consume an unbounded animation directly.
5. If distributing a pack, validate data-only safety, accessibility metadata, namespaced IDs, local fallbacks, collision behavior, and pack-level licensing. Include a safe preview descriptor and retain attribution.
6. Add history assertions for shown, suppressed, acknowledged, and expired outcomes where the runtime uses the new effect.
7. Add settings preview coverage, including unsupported surfaces, missing effects, invalid parameters, Reduce Motion, high contrast, and physical-preview consent.
8. Run the targeted effect registry, semantic router, finite policy, pack, history, studio, runtime, and accessibility tests, then perform a rendered UI check.

## Verification map

The authoritative tests are `tests/test_presentation_safety_compiler.py`, `tests/test_flash_analysis.py`, `tests/test_motion_shapes.py`, `tests/test_effect_registry.py`, `tests/test_semantic_effect_router.py`, `tests/test_finite_effect_policy.py`, `tests/test_effect_packs.py`, `tests/test_effect_history.py`, `tests/test_effect_history_store.py`, `tests/test_effect_studio.py`, and `tests/test_ambient_effect_runtime.py`. The Screen Bar's Swift copy of the compiler is checked by `tests/test_leds_fixtures_match_reference.py` (the fixtures are what Python says today) and the Swift parity suites `CompilerTests` and `FlashAnalysisTests` in `app/Tests/JRBarLEDSTests`. Add runtime and surface tests for every destination declared by an effect.

Acceptance requires source and rendered evidence: the definition validates, semantic selection is deterministic, policy is finite and accessible, packs remain inert JSON, history remains content-free, settings previews expose usable controls, and the installed surface honors suppression, Reduce Motion, power, and device-write policy.
