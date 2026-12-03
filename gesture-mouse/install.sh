#!/usr/bin/env bash
# One-time setup for Gesture Mouse on Raspberry Pi OS (64-bit).
set -e
cd "$(dirname "$0")"

echo "== Installing system packages =="
sudo apt-get update
sudo apt-get install -y python3-venv python3-dev build-essential python3-evdev libnotify-bin
sudo apt-get install -y playerctl grim || true
sudo apt-get install -y python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-gtklayershell-0.1 || echo "(overlay packages missing - Gesture Mouse will run without the on-screen overlay)"
sudo apt-get install -y python3-picamera2 || echo "(picamera2 not installed - fine if you use a USB webcam)"

echo "== Creating the Python environment =="
python3 -m venv --system-site-packages .venv
. .venv/bin/activate
python -m pip install --upgrade pip

if ! python -m pip install mediapipe opencv-python; then
  echo
  echo "MediaPipe didn't install for $(python --version). Trying Python 3.12 through uv instead..."
  if ! command -v uv >/dev/null 2>&1; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
  fi
  deactivate || true
  rm -rf .venv
  uv venv --python 3.12 .venv
  . .venv/bin/activate
  uv pip install mediapipe opencv-python evdev
  echo "(Note: this Python can't see the Pi camera library, so use a USB webcam.)"
fi
python -c "import evdev" 2>/dev/null || python -m pip install evdev
python -m pip install depthai || echo "(depthai not installed - only needed for Luxonis OAK cameras)"

echo "== Allowing OAK cameras (Luxonis) =="
echo 'SUBSYSTEM=="usb", ATTRS{idVendor}=="03e7", MODE="0666"' | sudo tee /etc/udev/rules.d/80-movidius.rules >/dev/null

echo "== Allowing the virtual mouse (uinput) =="
echo 'KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"' | sudo tee /etc/udev/rules.d/99-gesture-mouse-uinput.rules >/dev/null
echo uinput | sudo tee /etc/modules-load.d/gesture-mouse-uinput.conf >/dev/null
sudo modprobe uinput
sudo udevadm control --reload-rules && sudo udevadm trigger
sudo usermod -aG input,video "$USER"

echo "== Downloading the hand model =="
[ -f hand_landmarker.task ] || curl -L -o hand_landmarker.task \
  https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task

chmod +x run.sh
echo
echo "All set. Log out and back in (or reboot) once, then start it with:  ./run.sh"
