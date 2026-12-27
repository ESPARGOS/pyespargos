"""New firmware for the arrays: whether there is any, and how it gets onto them.

The sensors get their image through the running firmware, which is faster than the
serial bootloader that the update page of the web interface uses.
"""

from dataclasses import dataclass
from datetime import datetime
import http.client
import json
import select
import socket
import time

SERVER = "https://espargos.net/firmware"
SENSOR_COUNT = 8
UPLOAD_TIMEOUT = 60  # the array erases its flash memory before it takes data
RESTART_DELAY = 2  # the array still answers for half a second after it took the firmware
RESTART_TIMEOUT = 90


@dataclass(frozen=True)
class Image:
    text: str
    file: str
    path: str
    size: int | None = None  # of images that do not contain their name and version


# In this order, the version of the controller changes last. If something goes wrong
# on the way, the update is still offered, and doing it again repairs everything.
IMAGES = {
    "sensors": Image("sensor firmware", "espargos-sensor-firmware.bin", "api/v6/updates/sensors/application"),
    "web": Image("web interface", "espargos-controller-assets.bin", "api/v6/updates/partition?partition=web", size=3 << 20),
    "controller": Image("controller firmware", "espargos-controller-firmware.bin", "api/v6/updates/controller"),
}


def read_published(controller, sensors):
    """Version and build date by part, from the files on the server."""

    def read(text):
        build = json.loads(text)
        datetime.fromisoformat(build["build_date"].removesuffix("Z"))
        return str(build["build_version"]), build["build_date"]

    try:
        return {"controller": read(controller), "sensors": read(sensors)}
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"unexpected answer: {error!r}") from error


def is_newer(published, installed):
    """Builds are pairs of version and date. Versions are Git hashes, so only the dates have an order.

    The same version can be built again, with other tools. As on the update page of the array, the later build counts.
    """

    def date(build):
        return datetime.fromisoformat(build[1].removesuffix("Z"))

    return date(published) > date(installed)


def find_updates(installed, published):
    """The images to install, in the right order."""
    sensors = ["sensors"] if any(is_newer(published["sensors"], build) for build in installed.sensors) else []
    return sensors + (["web", "controller"] if is_newer(published["controller"], installed.controller) else [])


def find_differences(installed, published):
    """The images that turn the firmware into the published one, even if that is older."""
    sensors = ["sensors"] if any(build[0] != published["sensors"][0] for build in installed.sensors) else []
    return sensors + (["web", "controller"] if installed.controller[0] != published["controller"][0] else [])


def check_image(part, data, published):
    """The array checks the content itself. This finds login pages and files that changed in the meantime."""
    image = IMAGES[part]
    if image.size is not None:
        valid = len(data) == image.size
    else:  # see esp_app_desc_t
        version, name = (data[start : start + 32].split(b"\0")[0].decode(errors="replace") for start in (48, 80))
        valid = data[:1] == b"\xe9" and name == image.file.removesuffix(".bin") and version == published[part][0][:31]
    if not valid:
        raise ValueError(f"The {image.text} from the server is not the expected one. Check for updates again.")


def _upload(host, image, data, progress):
    connection = http.client.HTTPConnection(host, timeout=UPLOAD_TIMEOUT)
    try:
        connection.connect()
        # Otherwise, the operating system takes everything at once, and nobody knows how much has arrived
        connection.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 16384)
        connection.putrequest("POST", "/" + image.path)
        connection.putheader("Content-Type", "application/octet-stream")
        connection.putheader("Content-Length", str(len(data)))
        connection.endheaders()
        try:
            for start in range(0, len(data), 4096):
                # An early answer means that the array gave up. Windows forgets it when sending goes on.
                answered, ready, _ = select.select([connection.sock], [connection.sock], [], UPLOAD_TIMEOUT)
                if answered:
                    break
                if not ready:
                    raise TimeoutError(f"The array does not take the {image.text}.")
                connection.send(data[start : start + 4096])
                progress(start / len(data))
        except ConnectionError:
            pass
        try:
            response = connection.getresponse()
            answer = response.read().decode(errors="replace").strip()
        except ConnectionError as error:
            raise ConnectionError(f"The array closed the connection while it received the {image.text}. Please try again.") from error
    finally:
        connection.close()
    if response.status != 200:
        raise RuntimeError(answer or f"The array answered with status {response.status}.")


def _runs(host, part, version):
    """Whether the array has restarted with the new version."""
    connection = http.client.HTTPConnection(host, timeout=3)
    try:
        connection.request("GET", "/api/v6/device/firmware")
        answer = json.loads(connection.getresponse().read())
        if part == "controller":
            return answer["controller"]["version"] == version
        return [sensor["version"] for sensor in answer["sensors"]] == [version] * SENSOR_COUNT
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        return False
    finally:
        connection.close()


def install(host, parts, images, published, *, progress, cancelled):
    """Bring the images onto one array. ``progress`` gets a text and how much of this part is done.

    An upload is never interrupted, because the web interface would stay incomplete.
    """
    for part in parts:
        if cancelled():
            raise InterruptedError("The update was interrupted.")
        image = IMAGES[part]
        _upload(host, image, images[part], lambda done: progress(part, f"Installing the {image.text}", done))
        if part == "web":
            continue
        progress(part, "Waiting for the array to restart", 1.0)
        # If the same version was there before, only the time tells that this is not the answer from before the restart
        restarted, deadline = time.monotonic() + RESTART_DELAY, time.monotonic() + RESTART_TIMEOUT
        while time.monotonic() < restarted or not _runs(host, part, published[part][0]):
            if cancelled():
                raise InterruptedError("The update was interrupted.")
            if time.monotonic() > deadline:
                raise TimeoutError(f"After the update, the array does not report the new {image.text}. Its update page can show more.")
            time.sleep(0.5)
