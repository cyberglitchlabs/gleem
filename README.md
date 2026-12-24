# GLEEM

*GLEEM Logs Every Electron Measured.*

A Home Assistant integration for Brultech GreenEye Monitors. It is a rewrite of the built-in `greeneye_monitor` integration that uses the
same domain, so it replaces the built-in one while installed. Needs Home Assistant 2026.11+.

Status: running with one real GEM in Listen mode since December 2026. Connect mode and changing
GEM settings have only been tested with a simulated GEM. Back up Home Assistant before installing.

## Install

In the Marketplace (called HACS before Home Assistant 2026.11), add
`https://github.com/cyberglitchlabs/gleem` as a custom repository of type Integration, download
GLEEM and restart. Or copy `custom_components/greeneye_monitor` into your
`config/custom_components` and restart. New versions are published as GitHub releases.

Then add **GLEEM (GreenEye Monitor)** under Settings > Devices & services, and pick:

- **Listen**: the GEM sends to Home Assistant (same as the built-in integration).
- **Connect**: Home Assistant connects to the GEM's IP and port.

Use a BIN48 or BIN32 packet format. ECM-1220/1240 monitors are not supported.

## Moving from the built-in integration

Leave your `greeneye_monitor:` YAML in place for the first restart. The port and names are
imported, and power, voltage and temperature entities keep their IDs and history. Then
delete the YAML. Pulse rates are now always per minute, so check any pulse counter's units.

## Model, firmware and links

The GEM's device page shows its model, firmware (COM and ENG processors), serial number and the
MAC address Home Assistant sees it on (wired or WiFi, whichever it uses).
**Visit** there opens the network module's page, where WiFi and its password are set. The GEM's
own setup page is on port 8000 of the same address; readings pause while it is in setup mode.

GEMs with the WiFi/Ethernet module are found on the network automatically if they accept
connections on port 8000. A diagnostics download also asks that module, without changing
anything, for its version and whether its WiFi access point has a password.

## What you get

- One device per GEM, and one per CT channel, pulse counter and temperature probe.
  Rename a channel's device to "Dryer" and all its entities follow.
- Per channel: power (negative when exporting), current, energy, and energy returned
  where the GEM has counted any. Energy comes from the GEM's lifetime counters, so it
  works in the Energy dashboard with no helpers and survives Home Assistant restarts.
- Pulse counters as water, gas or plain meters (total and rate).
- Line voltage, temperatures and the GEM's own settings (below).
- A counter reading that no circuit could produce is held back until three packets agree,
  so a glitch cannot spike the Energy dashboard.
- In Connect mode a connection that goes quiet is closed and reopened.
- Entities go unavailable when the GEM goes quiet. Diagnostics can be downloaded.

Channels appear once they carry current. Under **Configure > Inputs and pulse meters** you
can choose them yourself (after that, new ones are no longer added automatically).

## GEM settings

Home Assistant reads the GEM's settings when it first hears from it, every hour after that,
and when you press **Read settings**. So changes made on the GEM's own web page show up here.

| Setting | Where | Can change |
| --- | --- | --- |
| CT type and range | each channel device | yes |
| Temperature unit | GEM device | yes |
| Packet interval | GEM device | yes |
| Clock | GEM device (Sync clock) | yes |
| Net metering, reversed polarity | each channel device | view only |
| PT type and range, packet format, channel count | diagnostics download | view only |

Nothing is written to the GEM unless you change it. After a change the settings are read
back, and you get an error if the GEM did not take it. A DashBox cannot pass commands, so
settings are unavailable through one. Channel names are kept in Home Assistant, not on the GEM.

## Who can send data

In Listen mode the port is open to your whole network, and the GEM's protocol has no password.
So GLEEM:

- Adds the first GEM it hears by itself, but asks under **Settings > Repairs** before adding another.
- Ignores a second address claiming to be a GEM that is still connected.
- Keeps at most 16 connections, and closes those that deliver nothing useful for 10 minutes.

For more protection, list your GEM's IP address under **Configure > Allowed devices**. Everything
else is then refused. Reserve the address in your router first, so that it does not change. An
address can still be faked by a device on the same network, so do not forward the port through
your router.

## Not done yet

Resetting counters, backing up and restoring settings, merged 240 V channels, setting up the
GEM's network, and automatic discovery of other models.

## Credits

The settings layout follows jkeljo's
[greeneye-monitor](https://github.com/jkeljo/greeneye-monitor) library (MIT, see [NOTICE](NOTICE)).
Holding back suspect counter readings and TCP keepalive follow ideas in
[jeffegg/greeneye_ha](https://github.com/jeffegg/greeneye_ha) (MIT).

## Development

    uv venv --python 3.14 && . .venv/bin/activate
    tools/install_test_deps.sh
    pytest
    python tools/fake_gem.py send <home-assistant-ip> 8000

Pull requests are tested on the oldest supported Home Assistant (from `hacs.json`) and the
current one. A weekly run tries the beta.

To release, raise `version` in `manifest.json`. Once that is merged and the checks pass, the
release is published automatically.
