# Strip-reader optical and printed hardware preparation

This is a new optical bench design. Archived camera scripts are evidence about
an old workflow, not software or calibration to revive. The archive inventory
found camera code and CAMERA_NOTES.md, but no CAD and no verified camera model.
The current agent has no V4L2 camera nodes. No specimen was photographed.

## Camera choice

For an ordinary Linux agent, start with a **colour USB UVC autofocus module with
an IR-cut filter**, rather than a CSI module that needs a Raspberry Pi host.
The provisional shortlist is **Arducam B0292, 8 MP IMX219 USB autofocus**. Its
[manufacturer selection guide](https://docs.arducam.com/UVC-Camera/USB2-UVC-Camera-Kit/Specs-and-Selection-Guide/)
lists a 5 cm to infinity focus range, but older and newer manufacturer documents
give 4 cm and 10 cm respectively. Plan for at least **100 mm lens-to-target** until
the actual revision is checked. The original 38 mm board mounting drawing is now
available in the [B0292 evidence note](strip-camera-b0292.md), which also records
the different 32 mm upgraded model. Confirm the exact delivered module drawing,
focus control and fixed exposure/white-balance controls before purchase/fitting;
the camera has not been tested by this project. Sensor name alone is not a SKU.
Avoid an IR-only/NoIR or monochrome camera for a visible-colour assay.

An existing UVC camera may be adequate if it passes the same checks. If a suitable
Raspberry Pi is already available, the standard visible-light Camera Module 3 is
an alternative with documented manual focus/exposure/colour controls, but its CSI
cable cannot connect directly to a normal PC USB port. See the official
[camera hardware](https://www.raspberrypi.com/documentation/accessories/camera.html)
and [camera software](https://www.raspberrypi.com/documentation/accessories/camera-software.html)
documentation. Do not buy a second camera before checking reusable hardware.

Arrival checks: enumerate formats and UVC controls, focus on the entire sample
and reference plane, then lock focus, exposure/gain, white balance, gamma and
processing where supported. Verify the actual settings after reconnecting and
after reboot. Disable HDR and changing scene enhancements. Use a lossless image
as the retained analysis input; JPEG-only acquisition remains explicitly flagged
as compressed source evidence even if later decoded into PNG.

`python tools/check_strip_camera.py` inventories the agent without capturing an
image or changing controls. Full device names/paths/control dumps are NAS-only;
console output contains counts and capability booleans. If host `v4l-utils` is
unavailable, `python tools/prepare_camera_tools.py` builds an isolated tools image
on the agent. Inventory uses it with network disabled, read-only root, dropped
capabilities and only the explicit camera device passed through. No camera or
NAS share is exposed during its version smoke check; host packages stay intact.

## Printed parts

Source: `hardware/strip-reader/reader.scad`. The `prototype/` directory contains
eight STL exports, an assembly preview and closed-edge/volume checks. These are
**dimensioned prototypes, not a validated or strip-specific final print set**.

| Part | Purpose | Prototype envelope (mm) |
| --- | --- | --- |
| Base | Rigid sample plane and locating rim | 148.8 x 84.8 x 7 |
| Removable drawer | Repeatable strip and reference positioning | 132 x 79 x 2.9 |
| Opaque hood | Exclude room light; hold light brackets | 144.8 x 80.8 x 130 |
| Removable roof | Interchangeable camera mount, slotted fixings | 144.8 x 80.8 x 3 |
| Two light brackets | Separate low-voltage LED/diffuser assembly | Pair: 68 x 12 x 11.29 |
| Fit coupon | Check channel width/tolerance before large prints | 40 x 20 x 5 |
| Original-B0292 camera plate | 34 mm PCB pattern, separate 48 mm roof interface | 58 x 58 x 3 |
| Optional height spacer | Raise the roof/camera for focus/FOV adjustment | 144.8 x 80.8 x 20 |

The 120 x 6 mm strip channel, 120 x 18 mm reference recess, 130 mm roof height and
24 mm optical opening are **placeholders**. The 48 mm slotted roof interface is
our own mounting pattern; it is not a claim about a camera PCB. The new plate's
34 mm pattern is supported by the original B0292 drawing, with nominal 2.6 mm PCB
holes and 2.8 mm printed clearance holes for M2.5 hardware. It is not for B029202.
Measure strip length/width/thickness, pad positions, camera lens/board/cable and
reference target before finalising. Reference and reagent faces must share the
imaging plane. Set height from measured field of view and usable focus, not the
nominal megapixel count. Print the small coupon first; verify drawer clearance,
light sealing and camera fit before printing the hood. No physical fit is proven.

The hood and both light brackets share an 18 mm mounting pitch. Rotate one bracket
onto each vertical front/rear wall. Turn the front bracket end-for-end (180 degrees
about its local Z axis before mounting) so both angled faces point inward and down
toward the sample plane; secure the
LED/diffuser assembly separately. The optional 20 mm spacer uses the same four
roof corner fasteners. Seal mating faces with an opaque gasket and seal around
the camera optical aperture/cable; verify darkness inside with room lighting
changed. Choose actual standoffs and screw lengths only after checking board
underside components, lens barrel and cable clearance. No PCB drilling is needed.

Use opaque matte material for the shell and a separate diffuse, neutral internal
liner. Use a removable washable or disposable sample-contact liner; bare printed
layers are not a cleanable clinical sample surface. Keep liquid away from the
camera/electronics. The prototype is not watertight. Use low-voltage diffused
white lighting from both sides, with no direct LED image or glare in any pad.
LED supply/driver, diffuser, fasteners, cable restraint and liner are separate
nonprinted items. Establish stable light output before the timed exposure.
Home-printed colour swatches are not a traceable calibration reference.

## Calibration and timing gates

The actual strip brand/model/lot and manufacturer instructions are required.
Never reuse guessed pad geometry, RGB values or generic read times from the old
application. Preserve dry-reference/blank images, light/camera settings, strip
lot/expiry, calibration version and timed raw captures on NAS. Use monotonic
elapsed time from the documented dip/removal event; wall-clock correction must
not change reaction timing. Read times may differ by pad. Reject ambiguous
orientation, blur, clipped channels, uneven illumination, glare, expired strips,
missing timing, failed controls or out-of-reference colour rather than inventing
results. No categorical values, concentrations, diagnoses or clinical alerts are
generated by this preparation. A future classifier remains an explicitly
estimated camera source and must be checked against appropriate known controls.
