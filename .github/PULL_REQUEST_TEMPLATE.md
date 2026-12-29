## What and why

<!-- The problem, what you saw, and how this fixes it. Link the issue if there is one. -->

## Tested on

- Receiver (model):
- Music Assistant version:
- Live on the receiver, or tests only:

Coding assistant used (fine either way): yes / no

## Checklist

- [ ] CI passes (tests and server checks against the pinned server commit and dev, catalog checks)
- [ ] The new test fails without the change, and expects what a receiver or its documentation says, or the intended behaviour (`AGENTS.md`, rules 1 and 2)
- [ ] A fix or a restructuring, not both (rule 5)
- [ ] No private data (IP or MAC addresses, serial numbers) in code, tests or logs
- [ ] If texts changed: in `strings.json` and every file in `denon_avr/translations/` (rule 11), short, and with the next step in an error (rules 17 and 18)
- [ ] If a setting is new or changed: pictures at phone width, light and dark (rule 20)
- [ ] No change to `denon_avr/_vendor/` other than an update described in its README
