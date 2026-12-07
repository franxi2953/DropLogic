# BOXMini — Capacitive Feedback

## Role in this setup

The system also instantiates `CapacitiveFeedbackModule`. Its current implementation is a reader for values already present in the system state, using a 10 × 10 grid. It does not acquire measurements from a capacitive sensor.

## Control in DropLogic

`system.capacitive_feedback.read_feedback(x, y)` reads the stored value at a grid position. This interface should not be interpreted as live droplet sensing or a demonstrated feedback loop in the modified BOXmini. The installed module version is `CapacitiveFeedbackV1`.

`BOXMini` → `CapacitiveFeedbackModule` → `CapacitiveFeedbackV1`

Back to [BOXMini](index.md).
