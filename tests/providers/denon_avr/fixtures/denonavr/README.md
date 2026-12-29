# Recorded receivers

Answers of real receivers over HTTP, from the test data of
[ol-iver/denonavr](https://github.com/ol-iver/denonavr) (`tests/xml/`), MIT licence, copyright
Oliver Götz; see `LICENSE` in this folder. They were anonymised there (every MAC address is
`0123456789AB`) and are used unchanged. `recordings.py` serves them to the tests.

| Receiver | Year | What it stands for |
|---|---|---|
| AVR-1912 | 2011 | no `Deviceinfo.xml` and no `AppCommand.xml`: one page per zone |
| AVR-X2000 | 2013 | port 80, one page per zone |
| AVC-X3700H | 2020 | port 8080, all zones in one `AppCommand.xml` answer |

There is no recording of Zone 2 of an AVR-1912. Where a test needs it, it takes the page of the
main zone with other values and says so.
