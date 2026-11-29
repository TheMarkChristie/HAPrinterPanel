# Changelog

## 0.6.4

- **Quiet hours**, 22:00 to 07:00 by default: a finished print and a low spool wait for 07:00; the filament running
  out, an error and a pause are sent without a sound. It can be unticked under Configure.
- Unticking every event under **When** now sends nothing (it sent all five).
- A label photo refused because another is being read is deleted too.
- Only a label photo this page has just uploaded can be read and deleted.

## 0.6.3 (29 November 2026)

A code review found these. Each fix has a test that fails without it.

| What changed | Why |
|---|---|
| A pause or an error is sent after 90 seconds, and dropped if the print carries on or finishes. Cancelling a print drops a waiting pause. | The printer passes through short error and pause states while it recovers, which sent false "stopped with an error" messages, also at night. |
| After an error has been sent, it is sent again only after the printer has been seen printing, completed or stopped, when the file is different, or after 12 hours. | One fault must not alert over and over, and a later fault must not stay silent for ever. |
| Finished prints, filament runout and the panel's own pause at a G-code line are still sent at once. | They are not passing states. |
| Sample print names in the tests and README are invented. | A public project should hold sample data only. |

The project history was restarted from this version, so earlier versions and releases are no longer published.
