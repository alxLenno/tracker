# Route recording and playback

Choose a device, optionally name the recording, then select **Start recording**.
Select **Stop recording** whenever the desired period ends. Saved routes appear
in the **Saved routes** selector. **Play/Pause**, **Stop / reset**, playback speed
and the timeline control the replay. **Back to live** restores the live map.
A past time window can also be saved and replayed using local-time inputs.

Recording saves a start/end bookmark in this browser's local storage. It does not
start or stop the ESP32, change its upload schedule, or consume extra SIM data.
The readings themselves remain on the server. Bookmarks survive page reloads,
but are not synchronized to other browsers; clearing browser storage loses them.
Removing a bookmark does not delete tracker readings.

The server retrieves a recording by the GPS sample time (or receipt time for
legacy messages). Late binary batches can therefore fill a stopped recording.
An open recording, including one restored after a page reload, remains open
until Stop recording is selected. This does not guarantee that the tracker was
powered, had a GPS fix, or retained its offline backlog throughout that time.

Playback uses the same GPS quality and stationary filtering as the live map.
It steps between measured fixes and preserves route breaks rather than
interpolating movement over gaps. Times estimated by the firmware or derived
from receipt time are identified in the playback status. The purple marker is
historical; green live markers are hidden during playback. Live telemetry remains
labelled as live. A recording can be stationary or contain no accepted fixes.

The authenticated/private-mode policy matches `/api/positions`; public demo mode
also permits reading `/api/route-history`. There is no public recording-write API.
The indexed history endpoint can read records older than the live 5,000-reading
window. It returns at most 50,000 matching samples per request, explicitly flags
truncation, and asks the viewer to choose a shorter window when that limit is hit.

## Weak-signal display

The live map can show the latest valid low-quality fix as an amber approximate
marker, labelled Weak GPS signal with satellite count and HDOP when available.
This is a separate display path: the original route filter is unchanged and
playback continues to use its accepted points. A bad fix is not added to a route
merely because an approximate marker is visible. Stale/invalid fixes and fewer
than four reported satellites do not receive approximate preview markers.
