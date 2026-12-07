# KiCad GUI in a box

KiCad 10 PCB editor running under a virtual display (Xvfb) in Docker, with the IPC API server
switched on, so the live bridge can be tested without anyone opening KiCad.

Base image: official `kicad/kicad:10.0.8` (Debian 13) plus Xvfb, xdotool, ImageMagick and
`kicad-python` (`kipy`) 0.9.3 in `/opt/kipy`.

## Build and run

From the repository root:

    docker build -t copperlint-kicad-gui:10.0.8 -f docker/kicad-gui/Dockerfile .
    docker run -d --name kbox --cpus 4 --shm-size 512m copperlint-kicad-gui:10.0.8

The entrypoint prints `API_READY_SECONDS=...` (about 7 s) once the API answers; it also creates
`/tmp/api_ready`. A demo board (`pic_programmer`, copied from the image) is open.

    docker exec kbox /opt/kipy/bin/python /opt/box_probe.py --shot /tmp/shot.png
    docker cp kbox:/tmp/shot.png .
    docker rm -f kbox

(Git Bash on Windows: set `MSYS_NO_PATHCONV=1` so `/opt/...` is not rewritten.)

## Tests

    pytest -m live tests/live

The `kicad_box` fixture starts and removes the container and skips with a reason when Docker or the
image is missing. The API socket (`/tmp/kicad/api.sock`) is inside the container, so tests run
kipy there via `kicad_box.python(...)` / `kicad_box.exec(...)`.

## Notes

- API switch: `~/.config/kicad/10.0/kicad_common.json` -> `"api": {"enable_server": true}`.
- KiCad still shows a modal first-run wizard ("KiCad Setup"); while it is open the API answers "not ready".
  There is no window manager, so the entrypoint finds the window by name, focuses it with xdotool and
  presses Escape, then Enter on the confirmation box (no screen coordinates).
- kipy has no undo method, but `KiCad().run_action("common.Interactive.undo")` works (also `common.Interactive.redo`, `common.Control.zoomFitScreen`).
- `create_items` on a layer that is not enabled on the board (User.1 on the demo) does nothing and
  reports no error; use an enabled layer such as Cmts.User.
