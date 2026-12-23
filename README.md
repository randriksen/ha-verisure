# Verisure for Home Assistant, with batteries

The Verisure integration from Home Assistant 2026.12.3 as a custom integration,
with a few additions. It uses the same domain, so it replaces the built-in
integration and keeps the existing entities, history and sign-in.

## What is different

- **Batteries.** Each device that Verisure reports a battery for gets a low
  battery sensor, and an estimated percentage when Verisure has one. They are
  read every 6 hours.
- **Emergencies.** An event entity for smoke, water leaks, break-ins and mice from
  Verisure's event log, with the room.
- **Device warnings.** An event entity for failed locking, lost and restored
  contact, tampering and low batteries, also with the room.
- **Short outages.** Verisure's servers regularly miss a single poll. Doors,
  windows, temperatures, humidity and the Ethernet status now keep their last
  reading for up to 3 minutes. The alarm, locks and plugs still turn
  unavailable right away, so they never show an old state.
- **Startup.** When Verisure refuses a valid session at startup, the integration
  tries twice more before it asks for a new sign-in. A wrong password is not
  retried.
- **Rate limits.** A rate limit while reading the overview now also makes the
  integration wait longer before the next try.
- **Old devices.** A device that Verisure no longer reports can be deleted from
  its page in Home Assistant.

## Status

The battery query comes from openHAB's Verisure binding. It uses the same
unofficial API as My Pages, so Verisure can change it at any time. It is tested
with one installation in Norway.

The low battery sensor has the status text from Verisure as an attribute. It is
unknown for `SUPERVISION`, which seems to mean that Verisure has lost contact
with the device.

Events are read once a minute, so they come up to a minute or so late, and what
happens while Home Assistant restarts is not reported. Do not rely on them as
your smoke or burglar alarm. What the codes mean comes from openHAB and the SIA
alarm standard. Real smoke, water and break-in events have not been tested.

## Install

Add this repository to HACS as an integration, download it and restart Home
Assistant. To go back, remove it and restart.

## Develop

The first commit is an unchanged copy of the built-in integration, so
`git diff` against it shows every change. The tests need Python 3.14:

    pip install "pytest-homeassistant[bluetooth]==2026.12.3" vsure==2.10.0 PyTurboJPEG av numpy
    pytest

Licensed under Apache 2.0, like Home Assistant.
