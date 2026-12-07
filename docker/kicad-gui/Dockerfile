# KiCad GUI under a virtual X display with the IPC API server enabled.
FROM kicad/kicad:10.0.8

USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      xvfb xdotool imagemagick x11-utils python3-venv procps \
 && rm -rf /var/lib/apt/lists/*

# kipy lives in its own venv so it cannot disturb KiCad's own Python; numpy and pyyaml let the
# copperlint package (daemon board sessions, lint) run next to it for the live tests.
ARG KIPY_VERSION=0.9.3
RUN python3 -m venv /opt/kipy \
 && /opt/kipy/bin/pip install --no-cache-dir "kicad-python==${KIPY_VERSION}" numpy pyyaml

COPY docker/kicad-gui/entrypoint.sh /usr/local/bin/entrypoint.sh
COPY bench/spikes/ipc/box_probe.py /opt/box_probe.py
COPY bench/spikes/ipc/ipc_spike_probe.py /opt/ipc_spike_probe.py
RUN chmod +x /usr/local/bin/entrypoint.sh

USER kicad
ENV DISPLAY=:99 \
    BOARD_SRC=/usr/share/kicad/demos/pic_programmer \
    BOARD_FILE=pic_programmer.kicad_pcb
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sleep", "infinity"]
