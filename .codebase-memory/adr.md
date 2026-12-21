# ADR: A habit's auto-detect mapping is a LIST of triggers — any match runs the timer

**Date:** 2026-12-21
**Status:** Accepted

## Context

Auto-detect paired each habit with exactly ONE window association: `_mappings`
was `{habit: MappingRule}` (one window class + one only-when / except-when
pattern pair), persisted as `{"habit": {"class": ...}}` or a legacy bare string.
A habit that is done in several programs (a terminal AND an editor project)
could not follow the work across them, and `pc_auto_detect_dialog.py` could
only edit that single rule. `MappingRule.matches` had one caller (`_tick`),
`describe` two (square menu, dialog) — the blast radius of widening the model
was contained.

## Decision

1. `AutoDetectController._mappings` becomes `{habit: [MappingRule, ...]}`
   (non-empty lists). ANY rule matching the active window counts as
   "focused", so switching straight from one trigger's window to another's
   continues the same session; everything else in the state machine
   (press-inside, idle stop, manual-stop suppress, A chip) stays per habit
   and untouched. `MappingRule` itself is unchanged.
2. One helper, `_active_match(rules)`, is the single place that turns a
   window into "this habit is being worked on"; `_tick` and
   `matched_rule(habit)` (the start flash's label) both go through it.
3. Config compatibility is by parser, not by migration: `rules_from_json`
   reads the legacy bare string, the single rule dict AND the current list;
   `_save_config` always writes the list form (`rules_to_json`).
4. API: `mapping_for()` returns the list or None (truthiness callers in
   `pc_bubble_widget.py` keep working unchanged); `set_rules()` installs a
   whole list, `set_rule()` remains the quick picker's "first trigger" path
   (replaces all); `mapping_class_for` is replaced by `mapped_classes()`
   (a set) so the picker ticks every class the habit reacts to.
5. The editor is a stack of self-contained `_TriggerGroup` widgets (own
   class row, own pattern lists) in a `QScrollArea` rather than a
   master-detail view: each group binds to its own state, so there is no
   "flush the editor into the previously selected item" step to get wrong.
   The summary is driven by the pattern lists' MODEL signals
   (`itemChanged` / `rowsInserted` / `rowsRemoved`), not by hand-placed
   emits — the first cut missed removals and trigger appends.

## Consequences

- One habit can have any number of triggers, each with its own qualifiers
  and exceptions; the timer starts/continues on whichever matches.
- Existing configs upgrade in place on load and are rewritten as lists on
  the next save; an older build reading the new file would see a list where
  it expects a dict and ignore the habit (no crash — `from_json` falls
  through to an empty rule).
- New public surface: `rules_from_json/rules_to_json`,
  `AutoDetectController.set_rules/matched_rule/mapped_classes/_active_match`;
  removed: `mapping_class_for`. Square-menu label is "Edit triggers…".
- Covered by smoke-test sections `[8a]` (state machine + persistence +
  upgrade path) and `[8b]` (editor); 237 checks.

