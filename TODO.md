# TODO

Work agreed and not yet started. Each item says what it is for, what is
already known, and what has to be answered before building. Remove an item
when it ships; the commit that ships it is its record.

## Drain and fill water meters: Phases 2 to 4

**The design is [`docs/WATER-METERS.md`](docs/WATER-METERS.md)**. Phases 0
and 1 have shipped — the meters and the drain valve are read by the Pi's
agent and stored in `meters.csv`, and the drain opens from the Control tab —
and that file's status line says what is left: hand entry of a meter
reading, gallons in place of inches in the calcium and volume fits, the two
dose-free volume measurements, and the water balance.

**Still to be answered before Phase 3:** a lab analysis of the tap water, for
the design's `[tap]` section. **Before Phase 4:** a first real run of the
fill meter. The inflow is an autofill that runs mainly in summer, so it
cannot be forced, and until it has run the fill line is read but not trusted.
