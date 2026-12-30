"""The photo tracer's camera metadata, and the parser that reads it."""

import io
import json
import os
import shutil
import struct
import subprocess
import tempfile

from ..selftest import check


def _apple_makernote(x, y, z, order=b"MM", tag=0x0008, typ=10, count=3):
    """An Apple MakerNote block carrying one acceleration vector.

    Built rather than borrowed. The alternative is a real iPhone photograph in
    the repository, which is somebody's house, somebody's GPS fix and a
    megabyte of it — for three numbers.
    """
    end = ">" if order == b"MM" else "<"
    hdr = b"Apple iOS\x00" + b"\x00\x01" + order
    n = 1
    val_off = len(hdr) + 2 + 12 * n + 4
    e = struct.pack(end + "HHII", tag, typ, count, val_off)
    if typ == 10:
        vals = b"".join(struct.pack(end + "ii", int(round(v * 1000000)), 1000000)
                        for v in (x, y, z))
    elif typ == 5:
        vals = b"".join(struct.pack(end + "II", int(round(abs(v) * 1000000)), 1000000)
                        for v in (x, y, z))
    else:
        # A type the parser must refuse. What the payload says is irrelevant —
        # it never gets that far — so it is filler of the right length.
        vals = b"\x00" * 24
    return hdr + struct.pack(end + "H", n) + e + struct.pack(end + "I", 0) + vals


def _photo(path, gravity=(0.0, -0.5, -0.86), focal35=24, mn=None):
    from PIL import Image
    im = Image.new("RGB", (4032, 3024), (30, 80, 140))
    ex = Image.Exif()
    ex[0x010F], ex[0x0110] = "Apple", "iPhone 15 Pro"
    sub = ex.get_ifd(0x8769)
    sub[0x927C] = _apple_makernote(*gravity) if mn is None else mn
    sub[0xA405] = focal35
    im.save(path, "JPEG", exif=ex.tobytes())


def t_the_camera_tilt_is_read_without_a_host_binary():
    """Apple writes the accelerometer into the photo; the server could not read it.

    tilt_from_gravity() turns that vector into the pitch and roll the
    ground-plane homography needs, so nobody has to type them. But it lives in
    the MakerNote, and only the exiftool path read one — and exiftool is not in
    the deploy image and is not going to be, because it brings perl with it.
    So the automatic tilt had never run on the machine that serves every
    visitor. It was documented as "a degradation, not a failure", and in
    production the degradation was total.
    """
    from .. import pool_shape as ps
    print("\n  photo — the camera tilt, read without exiftool")

    d = tempfile.mkdtemp()
    p = os.path.join(d, "fixture.jpg")
    _photo(p)

    meta = ps._exif_via_pillow(p)
    check("the model still comes through", meta.get("Model"), "iPhone 15 Pro")
    check("and the focal length", meta.get("FocalLengthIn35mmFormat"), 24)
    got = [round(float(v), 3) for v in (meta.get("AccelerationVector") or "").split()]
    check("and the acceleration vector, with no host binary",
          got, [0.0, -0.5, -0.86])

    # The whole point of reading it: a tilt nobody typed.
    t = ps.tilt_from_gravity(*got) if got else None
    check("which becomes a camera tilt", t is not None and round(t["tilt_deg"]), 60)



def t_a_hostile_maker_note_is_refused_not_guessed():
    """/api/photo is public, so these bytes come from a stranger.

    Every length is checked against the buffer before it is used, and anything
    not completely understood returns None rather than a guess: a wrong tilt is
    worse than no tilt, because no tilt asks the reader for one and a wrong one
    silently skews every distance taken off the photograph.
    """
    from .. import pool_shape as ps
    print("\n  photo — a MakerNote from a stranger")

    good = _apple_makernote(0.0, -0.5, -0.86)
    check("the good one reads", [round(v, 3) for v in ps.apple_acceleration(good)],
          [0.0, -0.5, -0.86])

    cases = {
        "not bytes at all": "Apple iOS\x00 and then some",
        "empty": b"",
        "truncated header": b"Apple iOS\x00\x00\x01",
        "another vendor": b"Nikon\x00\x00\x01MM" + good[14:],
        "a byte order it does not know": _apple_makernote(0, 0, -1, order=b"XX"),
        "a count that runs off the end": good[:14] + struct.pack(">H", 4000) + good[16:],
        "an offset past the end": (good[:14 + 2]
                                  + struct.pack(">HHII", 0x0008, 10, 3, 0xFFFF)
                                  + good[14 + 2 + 12:]),
        "the wrong number of components": _apple_makernote(0, 0, -1, count=2),
        "a type it does not accept": _apple_makernote(0, 0, -1, typ=3),
        "truncated mid-value": good[:-6],
    }
    for why, blob in cases.items():
        check(f"refused: {why}", ps.apple_acceleration(blob), None)

    # A zero denominator is a division, and a division is how a parser crashes.
    zero = bytearray(good)
    struct.pack_into(">i", zero, len(good) - 4, 0)
    check("refused: a zero denominator", ps.apple_acceleration(bytes(zero)), None)

    # Little-endian is accepted, because the format says so even if Apple
    # writes big-endian today.
    check("and a little-endian block still reads",
          [round(v, 3) for v in
           (ps.apple_acceleration(_apple_makernote(0.0, -0.5, -0.86, order=b"II")) or [])],
          [0.0, -0.5, -0.86])


def t_a_photo_with_no_maker_note_degrades_rather_than_breaks():
    """Most photographs are not from an iPhone, and the tracer still works on
    them — the reader is asked for the tilt instead."""
    from .. import pool_shape as ps
    from PIL import Image
    print("\n  photo — no MakerNote is not an error")

    d = tempfile.mkdtemp()
    p = os.path.join(d, "plain.jpg")
    Image.new("RGB", (800, 600), (200, 200, 200)).save(p, "JPEG")
    meta = ps._exif_via_pillow(p)
    check("the size is still read", (meta.get("ImageWidth"), meta.get("ImageHeight")),
          (800, 600))
    check("and no tilt is invented", meta.get("AccelerationVector"), None)
    check("a file that is not an image returns nothing at all",
          ps._exif_via_pillow(os.path.join(d, "nope.jpg")), {})


def t_the_camera_fields_are_read_from_the_original():
    """The converted copy has no metadata, so it must not be what is read.

    HEIC is what an iPhone writes by default. It is converted before anything
    else happens, and the converter the server uses — _pillow_to_jpeg — saves
    without an `exif=` argument, so the copy carries nothing. Reading the
    camera fields off that copy meant no model, no focal length and no tilt for
    the commonest kind of photograph there is.

    Asserted by watching which PATH each reader is handed, because the
    filenames are the whole question: original first, converted only as a
    fallback when Pillow cannot open the original.
    """
    import os
    import tempfile
    from .. import pool_shape as ps
    print("\n  photo — the camera fields come from the original")

    d = tempfile.mkdtemp()
    src = os.path.join(d, "fixture.jpg")
    _photo(src)

    seen = []
    real_pillow = ps._exif_via_pillow

    def spy_pillow(path):
        seen.append(("pillow", os.path.basename(path)))
        return real_pillow(path)

    ps._exif_via_pillow = spy_pillow
    try:
        out, err = ps.prepare_photo(open(src, "rb").read())
    finally:
        ps._exif_via_pillow = real_pillow

    check("the photo was accepted", err, None)
    check("the tilt survived the round trip", out and out.get("tilt_deg"), 59.8)
    check("and the model", out and out.get("model"), "Apple iPhone 15 Pro")
    # THE FIRST FILE ANY READER IS POINTED AT IS THE UPLOAD ITSELF.
    # prepare_photo writes the posted bytes to "in.bin" and names its
    # derivatives "conv.jpg" (the HEIC conversion) and "small.jpg" (the
    # resize). Naming them here couples this to an internal detail on purpose:
    # WHICH of the three is read is the entire question, and the distinction is
    # invisible from the outside because all three are the same picture.
    first = seen[0][1] if seen else None
    check("the first file read is the upload, not a derivative", first, "in.bin")
    check("and neither derivative is read before it",
          [n for _, n in seen[:1] if n in ("conv.jpg", "small.jpg")], [])


# An accelerometer reading from a real iPhone photograph of a real pool, taken
# in landscape from an upstairs window. Three numbers, which identify nothing.
# Kept because the failure it exposes only appears on a LANDSCAPE photograph,
# and every synthetic fixture written before it happened to be portrait.
_REAL_LANDSCAPE = (-0.8605535036, 0.02622615548, -0.4826886356)


def t_the_roll_is_measured_in_the_pictures_axes():
    """Apple reports the accelerometer in the HANDSET's frame; the photograph
    has since been turned upright.

    The EXIF orientation tag is the record of how far it was turned, and
    reading the vector without applying it leaves the roll out by exactly that
    much. For a pool that is ninety degrees, because nobody photographs a pool
    in portrait — so every real photograph took the branch nothing had tested.

    Measured on the photograph this came from: the device-frame roll is -91.7
    and the horizon in the picture is dead level. The tilt was right all along;
    it comes from the Z component alone and rotation about the lens axis does
    not touch it.

    This matters more than the numbers suggest. The page shows the tilt in a
    box the reader can correct, and applies the roll without ever showing it —
    so a wrong roll is the one value here that goes wrong in silence.
    """
    from .. import pool_shape as ps
    print("\n  photo — the roll belongs to the picture, not the handset")

    land = ps.tilt_from_gravity(*_REAL_LANDSCAPE, orientation=1)
    check("a landscape photo rolls by a degree or two",
          abs(land["roll_deg"]) < 5, True)
    check("and its tilt is read from the Z component",
          round(land["tilt_deg"], 1), 29.3)

    # The defect, stated: the same vector read in the old frame.
    old = ps.tilt_from_gravity(*_REAL_LANDSCAPE, orientation=6)
    check("read in the handset's frame it is ninety degrees out",
          round(old["roll_deg"]), -92)
    check("which the tilt does not notice",
          round(old["tilt_deg"], 1), round(land["tilt_deg"], 1))

    # The old default is preserved for anything that does not pass one.
    check("the default frame is the one this used to assume",
          ps.tilt_from_gravity(*_REAL_LANDSCAPE)["roll_deg"], old["roll_deg"])

    # Known orientations, level phone in each: no roll in any of them.
    for o, vec in ((1, (-1.0, 0.0, 0.0)), (3, (1.0, 0.0, 0.0)),
                   (6, (0.0, -1.0, 0.0)), (8, (0.0, 1.0, 0.0))):
        check(f"orientation {o}: a level phone has no roll",
              round(ps.tilt_from_gravity(*vec, orientation=o)["roll_deg"]), 0)

    # A mirrored or unknown orientation is not guessed at.
    unknown = ps.tilt_from_gravity(*_REAL_LANDSCAPE, orientation=5)
    check("an orientation it does not know gives no roll",
          unknown["roll_deg"], 0.0)
    check("but still gives the tilt, which does not depend on it",
          round(unknown["tilt_deg"], 1), 29.3)


def t_a_landscape_photo_resolves_to_a_ground_plane():
    """The end of the chain, and the reason the roll matters.

    With the handset-frame roll the ground homography for this photograph
    refused to solve at all — ninety degrees of roll puts most of the frame
    above the horizon, where rays never meet the water. That refusal was the
    system failing safe; a smaller error would have passed and quietly skewed
    every distance taken off the picture.
    """
    from .. import pool_shape as ps
    print("\n  photo — and it reaches a ground plane")

    t = ps.tilt_from_gravity(*_REAL_LANDSCAPE, orientation=1)
    ok = ps.camera_ground_points(1600, 900, 21.0, height_ft=12.0,
                                 tilt_deg=t["tilt_deg"], roll_deg=t["roll_deg"])
    check("the corrected roll solves the ground plane", ok is not None, True)

    bad = ps.tilt_from_gravity(*_REAL_LANDSCAPE, orientation=6)
    no = ps.camera_ground_points(1600, 900, 21.0, height_ft=12.0,
                                 tilt_deg=bad["tilt_deg"], roll_deg=bad["roll_deg"])
    check("and the handset-frame one did not", no is None, True)


def t_a_decompression_bomb_is_refused_before_it_is_decoded():
    """Bytes are not pixels, and /api/photo is a public POST.

    The upload was bounded at 60 MB on the wire and not at all on the decode.
    A PNG of 225 million white pixels is 246 KB compressed, passes that cap,
    and expands to roughly 675 MB of RGB inside a container whose mem_limit is
    512 MB — one request, one OOM kill, from anyone on the internet. Pillow's
    own bomb check only WARNS below 179 Mpx, so it does not stop it either.

    The guard reads the dimensions out of the file header with no imaging
    library, which is the only way to refuse a decode without performing it.
    """
    import struct
    import zlib
    from .. import pool_shape
    print("\n  photo — a decompression bomb is refused before anything decodes")

    def bomb(w, h):
        def chunk(tag, data):
            return (struct.pack(">I", len(data)) + tag + data
                    + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff))
        ihdr = struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)
        raw = b"".join(b"\x00" + b"\xff" * w for _ in range(h))
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
                + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))

    data = bomb(15000, 15000)
    check("the bomb is small enough to pass the byte cap",
          len(data) < 60 * 1024 * 1024, True)
    res, err = pool_shape.prepare_photo(data)
    check("but it is refused", res is None and bool(err), True)
    check("and the message says why, in pixels", "pixels" in (err or ""), True)
    # "The ceiling is below what the container can hold" was asserted here as
    # MAX_PIXELS * 3 < 512 MB, and a decode is not 3 bytes a pixel: it is
    # measured now, per format, by t_every_format_decodes_within_the_budget.
    # A photo any phone actually produces must still be accepted — a guard that
    # refuses the real case is the same defect in the other direction.
    ok, ok_err = pool_shape.prepare_photo(bomb(2400, 1600))
    check("an ordinary 2400x1600 photo is still accepted", ok_err, None)


def t_a_refill_cost_reads_the_bill_the_way_it_is_written():
    """The same price, in the three units a utility actually bills in.

    Nobody has a price per gallon in front of them. A US water bill quotes
    per CCF — a hundred cubic feet, 748 gallons — or per 1,000 gallons. Ask
    for "the rate per gallon" and the number to hand is 4.50, so a field with
    no unit beside it is a field that reports a 20,000 gallon refill as
    $90,000 and looks like it worked. The three units are checked against each
    other because being wrong by a factor of a thousand is the failure mode
    here, not an arithmetic slip.
    """
    from .. import pool_shape as ps
    print("\n  refill — the rate is read in the unit the bill uses")

    # $5.00 per 1,000 gallons IS $0.005 per gallon. Same pool, same money.
    a = ps.refill_cost(20000, 0.005, "gal")
    b = ps.refill_cost(20000, 5.00, "kgal")
    check("per-gallon and per-1,000-gallon agree on the same price",
          (round(a, 6), round(b, 6)), (100.0, 100.0))

    ccf = ps.refill_cost(20000, 4.50, "ccf")
    check("a per-CCF rate divides by 748, not by 1,000",
          round(ccf, 2), round(20000 / ps.GALLONS_PER_CCF * 4.50, 2))

    # THE CONVERSION IS DERIVED, NOT TYPED. 748.052 written out here would be
    # a second definition of what a cubic foot holds.
    check("a CCF is a hundred cubic feet of the one definition",
          round(ps.GALLONS_PER_CCF, 6),
          round(100 * ps.GALLONS_PER_CUBIC_FOOT, 6))

    # NOTHING TO SAY IS NOT ZERO. A confident $0.00 over an empty rate field
    # is a figure somebody could act on.
    check("no volume yet is None, not 0", ps.refill_cost(0, 0.005, "gal"), None)
    check("no rate yet is None", ps.refill_cost(20000, None, "gal"), None)
    check("a blank rate is None", ps.refill_cost(20000, "", "gal"), None)
    check("an unknown unit is None, not a guess",
          ps.refill_cost(20000, 4.50, "litres"), None)
    check("a negative rate is refused", ps.refill_cost(20000, -1, "gal"), None)
    # A ZERO RATE IS A REAL ANSWER -- a well, or water included in a fee.
    check("a rate of zero is an answer, not a missing one",
          ps.refill_cost(20000, 0, "gal"), 0.0)


def t_the_page_gets_the_rate_units_from_the_one_place_that_defines_them():
    """The browser divides by the same number the Python would.

    A CCF written as 748 in the page script is the second copy of a
    conversion that already has an owner, and the copy in a template string
    is the one no test reaches. The units travel as a JSON block, the same way
    the outlines and the chemical catalogue do.
    """
    from .. import panels, pool_shape as ps, render
    print("\n  refill — the units are handed over, not retyped")

    units = json.loads(panels.refill_units_json())
    check("every declared unit is exported",
          [u["key"] for u in units], [k for k, _, _ in ps.REFILL_RATE_UNITS])
    by = {u["key"]: u["gallons"] for u in units}
    check("with the gallons each one holds",
          (by.get("gal"), by.get("kgal"), round(by.get("ccf", 0), 6)),
          (1.0, 1000.0, round(ps.GALLONS_PER_CCF, 6)))

    # AND THE PAGE CARRIES IT. A block the script reads by id is a block that
    # has to be in the markup under that id. The JSON block is in TEMPLATE;
    # the figure is in the panel TEMPLATE interpolates, which is why this
    # asks each of them for its own half rather than one of them for both.
    check("the page carries the block the script reads",
          'id="refill-units"' in render.TEMPLATE, True)
    panel = panels.volume_panel(public=True)
    check("and the cost figure it writes into",
          'data-t="cost"' in panel, True)
    check("with a rate field and its unit",
          ('id="vol-rate"' in panel, 'id="vol-rate-unit"' in panel),
          (True, True))
    # PUBLIC TOO. The calculator is the public half of this product, and a
    # cost that only the owner can see would be the one reader who already
    # knows the number.
    check("the rate field is in the public build as well",
          'id="vol-rate"' in panels.volume_panel(public=True), True)
    # THE WHOLE TEMPLATE, not a window around the block.
    #
    # The first version searched only what followed the last mention of
    # "refill-units", and the UNITS array it was written to police sits a few
    # lines ABOVE that mention — so the region was wrong and the breaker that
    # hardcodes the conversion did not make this fail. The meta-check caught
    # it, which is the second time today a detector measured the wrong place.
    # There is nothing else in the page that wants these digits, so the
    # assertion is simply that they are not in it.
    check("the CCF conversion is nowhere in the page script",
          "748" in render.TEMPLATE, False)


class _HostWithoutTools:
    """A module that answers like `shutil` or `subprocess` on the image.

    The image carries none of sips, exiftool, magick, convert or heif-convert.
    `which` finds nothing and `run` records that it was asked, so a host program
    creeping back into the photo path is caught wherever this runs.
    """

    def __init__(self, real, asked):
        self._real, self._asked = real, asked

    def __getattr__(self, name):
        return getattr(self._real, name)

    def which(self, name, *a, **k):
        return None

    def run(self, argv, *a, **k):
        self._asked.append(argv[0] if argv else "")
        raise FileNotFoundError(argv[0] if argv else "")


def t_an_iphone_photo_is_prepared_with_only_the_dependencies():
    """HEIC is what an iPhone writes by default, and nothing put one through
    prepare_photo the way the server does: with Pillow and pillow-heif and no
    host program at all -- the only path there is now."""
    import io
    from .. import pool_shape as ps
    from ..selftest import skipped
    try:
        from PIL import Image
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        skipped("a HEIC prepared as the server prepares it",
                "no pillow-heif here (t_the_gates_run_on_what_the_image_ships says why)")
        return

    def encoded(fmt, w, h):
        b = io.BytesIO()
        Image.new("RGB", (w, h), (10, 120, 200)).save(b, fmt)
        return b.getvalue()

    asked = []
    real_shutil, real_subprocess = ps.shutil, ps.subprocess
    ps.shutil = _HostWithoutTools(real_shutil, asked)
    ps.subprocess = _HostWithoutTools(real_subprocess, asked)
    try:
        heic = encoded("HEIF", 4032, 3024)
        check("the fixture is a HEIC by its magic", ps.is_heic(heic), True)
        got, err = ps.prepare_photo(heic)
        check("a 4032x3024 HEIC is accepted with no host program", err, None)
        check("and shrunk to the page's 1600", got and (got["width"], got["height"]),
              (1600, 1200))
        check("and sent back as a JPEG", (got or {}).get("data_url", "")[:23],
              "data:image/jpeg;base64,")
        got, err = ps.prepare_photo(encoded("JPEG", 4032, 3024))
        check("a 4032x3024 JPEG is shrunk by Pillow too",
              (err, got and got["width"]), (None, 1600))
    finally:
        ps.shutil, ps.subprocess = real_shutil, real_subprocess
    check("and no host program was asked for", asked, [])


def _break_the_pillow_converter():
    """Make Pillow's conversion fail, as it would with pillow-heif missing."""
    from .. import pool_shape as ps
    real = ps._pillow_to_jpeg
    ps._pillow_to_jpeg = lambda *a, **k: False
    return lambda: setattr(ps, "_pillow_to_jpeg", real)


# THE FIXTURE FOR EACH FORMAT AT ITS CEILING, in the mode that costs most per
# pixel as measured: RGBA for PNG and WebP, L for BMP (its RGB form hits the
# byte cap long before the pixel ceiling), RGB for the rest.
_CEILING_MODES = {"jpeg": ("JPEG", "RGB"), "gif": ("GIF", "L"), "png": ("PNG", "RGBA"),
                  "bmp": ("BMP", "L"), "heic": ("HEIF", "RGB"), "webp": ("WEBP", "RGBA")}

_FIXTURES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures")
_COMMITTED = {"heic": "ceiling-heic.heic", "webp": "ceiling-webp.webp"}

_MAKE = r'''
import sys
from PIL import Image
import pillow_heif; pillow_heif.register_heif_opener()
Image.MAX_IMAGE_PIXELS = None
fmt, mode, w, h, out = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), sys.argv[5]
g = Image.linear_gradient("L").resize((w, h))
im = g if mode == "L" else Image.merge(mode, [g] * len(mode))
kw = {"PNG": {"compress_level": 1}, "WEBP": {"lossless": True}, "HEIF": {"quality": 60}}
im.save(out, fmt, **kw.get(fmt, {}))
'''

# Run in a process of its own, so that what it measures is one upload: its own
# peak (which must stay small -- the decode is not in here) and its child's.
_MEASURE = r'''
import json, resource, sys
sys.path.insert(0, sys.argv[1])
from poolhound import pool_shape as ps
data = open(sys.argv[2], "rb").read()
unit = 1 if sys.platform == "darwin" else 1024


# THIS PROCESS'S OWN PEAK, NOT ITS PARENT'S. Linux carries ru_maxrss across
# exec, so in the image's build gate -- where the selftest that starts this
# process has grown to hundreds of MB -- the decode could run right here and
# never rise above the inherited figure: the breaker that puts it here went
# unnoticed in the image while it fired on the Mac. VmHWM belongs to the
# address space, which exec replaces.
def peak():
    try:
        with open("/proc/self/status") as f:
            return next(int(l.split()[1]) * 1024 for l in f if l.startswith("VmHWM:"))
    except (OSError, StopIteration):
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * unit


base = peak()
res, err = ps.prepare_photo_bounded(data)
print(json.dumps({"err": err, "width": (res or {}).get("width"),
    "self": peak() - base,
    "child": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * unit}))
'''


def _measure_upload(path):
    import json
    import subprocess
    import sys
    from .. import config
    r = subprocess.run([sys.executable, "-I", "-c", _MEASURE, config.root(), path],
                       capture_output=True, text=True, timeout=300)
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"err": "the measuring process said nothing: "
                       + (r.stderr.strip().splitlines() or ["?"])[-1]}


def t_every_format_decodes_within_the_budget():
    """Each format at exactly its pixel ceiling, decoded the way the server
    decodes it -- in the child, on Pillow, with no host program -- and measured.

    The ceiling was justified by arithmetic (40 Mpx x 3 bytes < 512 MB), and
    the arithmetic was wrong by a factor of four to seven: a 40 Mpx HEIC upload
    was OOM-killed in a container built like the server's while every gate here
    passed, because this workstation shrank it with sips in a process nobody
    measured. Measured, not argued, so a ceiling that grows past the budget --
    or a Pillow that starts costing more -- fails here."""
    import math
    import os
    import subprocess
    import sys
    import tempfile
    from .. import pool_shape as ps
    from ..selftest import skipped
    try:
        import PIL                                          # noqa: F401
        import pillow_heif
    except ImportError:
        skipped("every format decodes within the budget", "no Pillow or pillow-heif here")
        return
    pillow_heif.register_heif_opener()      # this process opens the HEIC fixture's header
    budget_mb = ps.PHOTO_DECODE_BUDGET >> 20
    d = tempfile.mkdtemp(prefix="ph-ceiling-")
    for kind, (fmt, mode) in _CEILING_MODES.items():
        px = ps.PIXEL_CEILINGS[kind]
        w = int(math.sqrt(px * 4 / 3))
        h = px // w
        if kind in _COMMITTED:
            # Committed, because their ENCODERS cost more than the decode being
            # measured: building the 25 Mpx HEIC was OOM-killed in a container
            # with the server's 512 MB, where the decode itself fits. A gradient
            # compresses to a few KB. Held to the ceiling, so a ceiling that
            # moves cannot leave the fixture measuring the old one.
            path = os.path.join(_FIXTURES, _COMMITTED[kind])
            from PIL import Image
            with Image.open(path) as im:
                fw, fh = im.size
            check(f"the committed {kind.upper()} fixture is at its ceiling "
                  f"(regenerate it with checks.photo._MAKE if the ceiling moved)",
                  px * 0.98 <= fw * fh <= px, True)
            w, h = fw, fh
        else:
            path = os.path.join(d, f"{kind}.{fmt.lower()}")
            subprocess.run([sys.executable, "-c", _MAKE, fmt, mode, str(w), str(h), path],
                           check=True, capture_output=True, timeout=300)
        got = _measure_upload(path)
        check(f"a {w}x{h} {kind.upper()} ({px / 1e6:g} Mpx, its ceiling) is accepted",
              got.get("err"), None)
        check(f"and decodes in its child within {budget_mb} MB",
              (got.get("child") or 0) <= ps.PHOTO_DECODE_BUDGET, True)
        check("and not in the process that asked for it",
              (got.get("self") or 0) < 48 * 1024 * 1024, True)
        if kind not in _COMMITTED:
            os.remove(path)
    os.rmdir(d)


def t_the_ceiling_is_the_decoders_format_not_the_bytes():
    """The pixel ceiling is chosen by the format Pillow will decode.

    It was chosen by sniffing: is_heic() looks for "ftypheic" in the first 64
    bytes, and a WebP can carry those bytes in an ICC chunk that early. Pillow
    decodes it as the WebP it is -- the costliest format per pixel -- under
    HEIC's ceiling, nearly twice WebP's. The ceilings are shrunk here so a
    small image stands for a large one; the refusal comes before any decode."""
    import io
    from .. import pool_shape as ps
    from ..selftest import skipped
    try:
        from PIL import Image
    except ImportError:
        skipped("the ceiling is the decoder's format", "no Pillow here")
        return
    buf = io.BytesIO()
    Image.new("RGB", (200, 200), (40, 90, 160)).save(
        buf, "WEBP", icc_profile=b"\0\0\0\x18ftypheic" + b"\0" * 64)
    data = buf.getvalue()
    check("a WebP can carry HEIC's magic where the sniff looks", ps.is_heic(data), True)
    real = dict(ps.PIXEL_CEILINGS)
    ps.PIXEL_CEILINGS.update({"webp": 10_000, "heic": 10**9})
    try:
        res, err = ps.prepare_photo(data)
        check("it is held to WebP's ceiling, not HEIC's", res is None and "WEBP" in (err or ""), True)
    finally:
        ps.PIXEL_CEILINGS.clear()
        ps.PIXEL_CEILINGS.update(real)


def _break_the_format_choice():
    """Choose the ceiling by sniffing the bytes again."""
    from .. import pool_shape as ps
    real = ps.decoded_size_and_format
    ps.decoded_size_and_format = lambda path, data: (real(path, data)[0], None)
    return lambda: setattr(ps, "decoded_size_and_format", real)


def _compose_mb(text, key):
    import re
    m = re.search(rf"^\s*{key}:\s*(\d+)([mg])\s*$", text, re.M)
    return None if not m else int(m[1]) * (1024 if m[2] == "g" else 1)


def t_the_photo_path_fits_in_the_containers_memory():
    """What mem_limit has to hold while a photo is in hand, added up from the
    numbers the code enforces, against the numbers compose sets.

    This process, the bytes being read, the copy the decode stages in /tmp --
    a tmpfs, so memory -- and one decode budget per decode slot. With two slots,
    a 60 MB cap and a 150 MB read budget it came to well over 512 MB, which is
    what let one public upload end the server."""
    import os
    import re
    from .. import config, pool_shape as ps, server as S
    from ..selftest import skipped
    p = os.path.join(config.root(), "deploy", "compose.poolhound.yml")
    if not os.path.exists(p):
        skipped("the photo path against compose's limits", "no deploy/ in this tree")
        return
    with open(p, encoding="utf-8") as f:
        text = f.read()
    limit_mb = _compose_mb(text, "mem_limit")
    tmp = re.search(r"-\s*/tmp:size=(\d+)m", text)
    check("compose names a mem_limit", bool(limit_mb), True)
    check("and a size for the /tmp tmpfs", bool(tmp), True)
    if not (limit_mb and tmp):
        return
    mb = 1024 * 1024
    need = (ps.SERVER_SHARE + S.UPLOAD_BUDGET + ps.MAX_PHOTO_BYTES
            + S.PHOTO_SLOTS * ps.PHOTO_DECODE_BUDGET)
    check(f"server {ps.SERVER_SHARE // mb} + reads {S.UPLOAD_BUDGET // mb} + staged "
          f"{ps.MAX_PHOTO_BYTES // mb} + {S.PHOTO_SLOTS} x decode "
          f"{ps.PHOTO_DECODE_BUDGET // mb} MB fit in mem_limit {limit_mb} MB",
          need <= limit_mb * mb, True)
    check("the staged copy fits in the /tmp tmpfs",
          S.PHOTO_SLOTS * ps.MAX_PHOTO_BYTES <= int(tmp[1]) * mb, True)
    check("the server takes no larger an upload than the photo reader",
          S.PHOTO_MAX_BYTES, ps.MAX_PHOTO_BYTES)


def _service_block(text, name):
    """One service's lines from the compose fragment, header to the next service."""
    import re
    m = re.search(rf"^  {re.escape(name)}:\n(.*?)(?=^  \S|\Z)", text, re.M | re.S)
    return m.group(1) if m else ""


def t_the_cron_jobs_spend_their_own_memory():
    """The sum above holds only if nothing else runs in the server's container.

    collect.sh ran every cron job with `docker compose exec` into it, so render,
    watch and the collectors spent the same 512 MB as the server and the photo
    decode, and the sum counted none of them. On the server, the server process alone peaked
    at 92 MB and the container at 157 with the jobs in it. They run in
    poolhound-jobs now, with a limit of their own and the same lock volume."""
    import os
    import re
    from .. import config
    from ..selftest import skipped
    root = config.root()
    cs, cf = (os.path.join(root, "deploy", n) for n in ("collect.sh", "compose.poolhound.yml"))
    if not (os.path.exists(cs) and os.path.exists(cf)):
        skipped("the cron jobs' own memory", "no deploy/ in this tree")
        return
    with open(cs, encoding="utf-8") as f:
        code = "\n".join(l for l in f.read().replace("\\\n", " ").splitlines()
                         if not l.lstrip().startswith("#"))
    with open(cf, encoding="utf-8") as f:
        frag = f.read()
    check("collect.sh never execs a job into the server's container",
          re.findall(r"docker compose exec[^\n]*", code), [])
    runs = re.findall(r"docker compose run\b[^\n]*", code)
    check("and runs every job in poolhound-jobs",
          bool(runs) and all(re.search(r"\spoolhound-jobs\s", r) for r in runs), True)
    jobs, server = _service_block(frag, "poolhound-jobs"), _service_block(frag, "poolhound")
    check("which has a memory limit of its own", bool(re.search(r"^\s+mem_limit:", jobs, re.M)), True)
    check("and is not started as a service", '"jobs"' in jobs, True)
    check("and both take their locks in the same volume",
          ("- poolhound_locks:/run/poolhound" in jobs,
           "- poolhound_locks:/run/poolhound" in server), (True, True))


def t_the_server_share_is_read_from_the_serving_process():
    """memwatch picks the serving process out of the container's /proc.

    bootstrap-server.sh --check holds pool_shape.SERVER_SHARE against this
    number, measured on the server. Read from a /proc laid out as the container's is:
    tini, which echoes the command, the server, and a cron job that is larger
    than either and is not the server."""
    import os
    import shutil
    import tempfile
    from .. import memwatch
    root = tempfile.mkdtemp(prefix="ph-proc-")
    try:
        for pid, argv, kb in (("1", ["/usr/bin/tini", "--", "python", "/app/bin/serve"], 1424),
                              ("7", ["python", "/app/bin/serve"], 92560),
                              ("9", ["python", "/app/bin/watch"], 400000)):
            os.mkdir(os.path.join(root, pid))
            with open(os.path.join(root, pid, "cmdline"), "wb") as f:
                f.write(b"\0".join(a.encode() for a in argv) + b"\0")
            with open(os.path.join(root, pid, "status"), "w") as f:
                f.write(f"Name:\tpython\nVmHWM:\t{kb} kB\nVmRSS:\t{kb} kB\n")
        check("the serving process's own peak, not tini's or a job's",
              memwatch.peak_of(memwatch.SERVER_CMD, proc=root), 92560 * 1024)
        check("and nothing found is 0, which the check reports as unmeasured",
              memwatch.peak_of("bin/nothing", proc=root), 0)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _break_the_server_pick():
    """Take the peak of every process in the container."""
    from .structure import _break_live_code
    return _break_live_code("poolhound/memwatch.py", "poolhound.memwatch",
                            "endswith(cmd_part)", "endswith(\"\")")


def t_a_new_memory_high_records_what_was_running():
    """memwatch.watch writes down every thread each time the peak rises by STEP.

    The server's peak (116 MB) was 35 MB over what a render of the same history
    costs, and a peak alone says nothing about what set it. Fed a sequence of
    readings, the watcher records the first, skips a rise smaller than STEP,
    records the next two, and names a thread that said what it was doing --
    with the frames of this package that it was in, and without itself."""
    import threading
    from .. import memwatch
    mb = 1 << 20
    readings = iter([(10 * mb, 9 * mb), (11 * mb, 10 * mb), (13 * mb, 12 * mb),
                     (13 * mb, 8 * mb), (20 * mb, 19 * mb)])
    saved = []
    ready, release = threading.Event(), threading.Event()

    def busy():
        memwatch.doing("POST /api/photo")
        ready.set()
        release.wait(10)

    t = threading.Thread(target=busy, name="busy-request", daemon=True)
    t.start()
    ready.wait(10)
    try:
        record = memwatch.watch(read=lambda: next(readings), save=saved.append,
                                sleep=lambda s: None, polls=5)
    finally:
        release.set()
        t.join(10)
    peaks = record["peaks"]
    check("one entry per new high of at least STEP",
          [p["hwm"] // mb for p in peaks], [10, 13, 20])
    check("saved each time, so a process that dies keeps its record", len(saved), 3)
    named = [x for x in peaks[-1]["threads"] if x.get("doing")]
    check("the thread that named its work is in the record, first",
          (peaks[-1]["threads"][0].get("doing"), [x["thread"] for x in named]),
          ("POST /api/photo", ["busy-request"]))
    check("with where it was, in this package",
          any("photo.py" in w and "busy" in w for w in named[0]["where"]), True)
    check("and the watcher does not describe itself",
          any(x["thread"] == threading.current_thread().name for x in peaks[-1]["threads"]),
          False)
    check("and what was busy at the poll before the rise, which a render that "
          "finished inside one poll is only seen in",
          [x.get("doing") for x in peaks[-1]["before"]], ["POST /api/photo"])
    import io
    out = io.StringIO()
    memwatch.why(record, out)
    check("and --why prints the highs and the work", 
          ("peak 20 MB" in out.getvalue(), "[POST /api/photo]" in out.getvalue()), (True, True))

    memwatch.doing("GET /\x1b]0;owned\x07\x1b[2J")
    check("a client's path is stored without what a terminal would obey",
          memwatch._doing[threading.get_ident()], "GET /?]0;owned??[2J")
    out = io.StringIO()
    memwatch.why({"peaks": [{"hwm": 1, "threads": [
        {"thread": "t\x1b[31m", "doing": "x\x1b[2J", "where": ["a\x07"]}]}]}, out)
    check("and printed without it, though the file says otherwise",
          "\x1b" in out.getvalue() or "\x07" in out.getvalue(), False)
    memwatch._doing.pop(threading.get_ident(), None)

    def broken():
        raise OSError("no /proc")
    check("a reading that fails is not a crash of the server it watches",
          memwatch.watch(read=broken, save=saved.append, sleep=lambda s: None,
                         polls=3)["peaks"], [])


def _break_the_memory_step():
    """Record every poll, not only a new high."""
    from .structure import _break_live_code
    return _break_live_code("poolhound/memwatch.py", "poolhound.memwatch",
                            "hwm >= last + STEP", "hwm >= last")


def t_a_reply_from_outside_is_read_with_a_ceiling():
    """Every reply from a service we do not run goes through httpread.

    weather, leslies, waterguru, the assistant's error body, the Pi's AqualinkD
    and sync replies all read to the end with r.read(). On a workstation an
    enormous reply is only memory; on the server the job reading it has a hard
    limit, and on the Pi it is the agent that holds the panel."""
    import io
    import os
    import re
    from .. import config, httpread
    check("a reply within its ceiling is read whole",
          httpread.read_capped(io.BytesIO(b"x" * 10), 10), b"x" * 10)
    try:
        httpread.read_capped(io.BytesIO(b"x" * 11), 10)
        refused = False
    except httpread.TooLarge:
        refused = True
    check("one byte past it is refused, not truncated", refused, True)
    check("a prefix read takes only the prefix",
          httpread.read_head(io.BytesIO(b"x" * 100), 7), b"x" * 7)
    pkg = os.path.join(config.root(), "poolhound")
    whole = []
    for name in sorted(os.listdir(pkg)):
        if not name.endswith(".py") or name.startswith(("checks_", "selftest")) \
                or name == "httpread.py":
            continue
        with open(os.path.join(pkg, name), encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                if re.search(r"\b(r|e|resp|response)\.read\(\)|\br\.json\(\)(?!\.then)", line) \
                        and ".then(" not in line:
                    whole.append(f"{name}:{n}")
    check("no module reads an outside reply to its end", whole, [])


def _break_the_weather_ceiling():
    """Read Open-Meteo's answer whole again."""
    from .structure import _break_source_file
    return _break_source_file(
        "poolhound/weather.py",
        'json.loads(read_capped(r, JSON_CAP, source).decode("utf-8", "replace"))',
        'json.loads(r.read().decode("utf-8", "replace"))')


def _break_the_jobs_container():
    """Run the cron jobs inside the server's container again."""
    from .structure import _break_source_file
    return _break_source_file(
        "deploy/collect.sh",
        "  docker compose run --rm -T --no-deps -e POOLHOUND_RUN_BY=",
        "  docker compose exec -T -e POOLHOUND_RUN_BY=")


def t_a_decode_the_kernel_kills_is_an_answer_not_a_crash():
    """The child is the process the kernel kills when a decode outgrows its
    room (it asks to be, with oom_score_adj). What the person is told, and what
    is left behind in /tmp -- which is memory -- is the whole of the contract."""
    import glob
    import os
    import signal
    import sys
    import tempfile
    from .. import pool_shape as ps
    before = set(glob.glob(os.path.join(tempfile.gettempdir(), "poolhound-photo-child-*")))
    res, err = ps.prepare_photo_bounded(
        b"x", argv=[sys.executable, "-c",
                    f"import os; os.kill(os.getpid(), {int(signal.SIGKILL)})"])
    check("a killed decode is an answer", (res, err), (None, ps.TOO_BIG_TO_DECODE))
    after = set(glob.glob(os.path.join(tempfile.gettempdir(), "poolhound-photo-child-*")))
    check("and leaves no scratch behind", sorted(after - before), [])
    res, err = ps.prepare_photo_bounded(b"x", argv=[sys.executable, "-c", "print('{not json')"])
    check("a child that answers nonsense is an answer too", res is None and bool(err), True)
    # So that a breaker run, which keeps every scratch, leaves none behind either.
    for left in set(glob.glob(os.path.join(tempfile.gettempdir(),
                                           "poolhound-photo-child-*"))) - before:
        __import__("shutil").rmtree(left, ignore_errors=True)


def t_the_decode_child_asks_to_be_the_one_killed():
    """oom_score_adj 1000: when the container runs out, the kernel picks the
    decode, not the server. Linux only; there is nothing to steer elsewhere."""
    import sys
    from ..selftest import skipped
    if sys.platform.startswith("linux"):
        out = __import__("subprocess").run(
            [sys.executable, "-I", "-c",
             "import sys; sys.path.insert(0, sys.argv[1]); import io, contextlib\n"
             "from poolhound import pool_shape as ps\n"
             "sys.stdin = io.TextIOWrapper(io.BytesIO(b''))\n"
             "with contextlib.redirect_stdout(io.StringIO()): ps._photo_child(1600)\n"
             "print(open('/proc/self/oom_score_adj').read().strip())",
             __import__("poolhound.config", fromlist=["root"]).root()],
            capture_output=True, text=True, timeout=60).stdout.strip().splitlines()
        check("the child asks to be the one the kernel kills", out[-1:] == ["1000"], True)
    else:
        skipped("the child's oom_score_adj", "no OOM killer to steer off Linux")


def _break_the_webp_ceiling():
    """Let a WebP over three times the measured ceiling through: on disk, for the
    child that decodes it, and here, where the fixture is sized."""
    from .. import pool_shape as ps
    from .structure import _break_source_file
    undo = _break_source_file("poolhound/pool_shape.py", '"webp": 12_000_000}',
                              '"webp": 40_000_000}')
    if undo is None:
        return None
    real = ps.PIXEL_CEILINGS["webp"]
    ps.PIXEL_CEILINGS["webp"] = 40_000_000

    def both():
        ps.PIXEL_CEILINGS["webp"] = real
        undo()
    return both


def _break_the_child():
    """Decode in the asking process again."""
    from .structure import _break_source_file
    return _break_source_file(
        "poolhound/pool_shape.py",
        '    scratch = tempfile.mkdtemp(prefix="poolhound-photo-child-")\n',
        '    return prepare_photo(data, max_px)\n'
        '    scratch = tempfile.mkdtemp(prefix="poolhound-photo-child-")\n')


def _break_the_memory_sum():
    """Two decode slots again."""
    from .. import server as S
    real = S.PHOTO_SLOTS
    S.PHOTO_SLOTS = 2
    return lambda: setattr(S, "PHOTO_SLOTS", real)


def _break_the_oom_steer():
    """The child no longer volunteers."""
    from .structure import _break_source_file
    return _break_source_file("poolhound/pool_shape.py", 'f.write("1000")', 'f.write("0")')


def _break_the_scratch_cleanup():
    """Leave the child's scratch where a killed child left it. BEHAVIOUR, not
    source: the detector calls prepare_photo_bounded in this process, which
    loaded pool_shape long before any file could be rewritten."""
    import shutil
    from .. import pool_shape as ps

    class KeepsEverything:
        def __getattr__(self, name):
            return getattr(shutil, name)

        def rmtree(self, *a, **k):
            return None
    ps.shutil = KeepsEverything()
    return lambda: setattr(ps, "shutil", shutil)


def _register():
    from .structure import PROVES
    PROVES.append((t_an_iphone_photo_is_prepared_with_only_the_dependencies,
                   _break_the_pillow_converter,
                   "a HEIC with no converter on the server"))
    PROVES.extend([
        (t_every_format_decodes_within_the_budget, _break_the_webp_ceiling,
         "a 40 Mpx WebP let through, which needs more than the budget"),
        (t_every_format_decodes_within_the_budget, _break_the_child,
         "a photo decoded in the process that serves every page"),
        (t_the_ceiling_is_the_decoders_format_not_the_bytes, _break_the_format_choice,
         "a WebP given HEIC's ceiling by the bytes it starts with"),
        (t_the_photo_path_fits_in_the_containers_memory, _break_the_memory_sum,
         "two decode slots, which do not fit in mem_limit"),
        (t_the_cron_jobs_spend_their_own_memory, _break_the_jobs_container,
         "a cron job exec'd into the server's container again"),
        (t_the_server_share_is_read_from_the_serving_process, _break_the_server_pick,
         "a container's largest process taken for the server"),
        (t_a_new_memory_high_records_what_was_running, _break_the_memory_step,
         "every poll of the server's memory written down, not each new high"),
        (t_a_reply_from_outside_is_read_with_a_ceiling, _break_the_weather_ceiling,
         "Open-Meteo's answer read to its end again"),
        (t_the_decode_child_asks_to_be_the_one_killed, _break_the_oom_steer,
         "a decode child the kernel would not pick before the server"),
        (t_a_decode_the_kernel_kills_is_an_answer_not_a_crash, _break_the_scratch_cleanup,
         "a killed child's copy of the upload left in the /tmp tmpfs"),
    ])


_register()
