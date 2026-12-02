# B0292 camera plate and optical evidence

Technical research only; no physical camera was inspected or tested. Identify the
actual camera/revision before selecting this plate or buying another camera.

## Original B0292 mounting evidence

The Arducam-authored B0292 datasheet V1.0, dated 28 December 2020, provides this
nominal drawing (PDF page 4, printed page 3):

| Feature | Published dimension |
| --- | --- |
| PCB outline | 38.00 x 38.00 mm |
| Outer four-hole pattern | 34.00 x 34.00 mm |
| Outer hole radius / diameter | R1.30 mm / diameter 2.60 mm |
| Inner four-hole pattern | 28.00 x 28.00 mm |
| Inner hole radius / diameter | R1.40 mm / diameter 2.80 mm |
| Central optical-axis cross | 19.00 mm from right edge and 19.00 mm from bottom |

A 32 mm mounting pitch is not documented for this original board. The drawing
does not specify lens Z height, PCB thickness, component clearances or tolerances.
Allowances for printing, fasteners and clearance are design choices, not these
manufacturer dimensions. Arducam's linked product page also offers an
[original B0292 STEP model](https://www.uctronics.com/download/Mechanical_Drawing/B0292.STEP);
its geometry was not inspected in this research.

Source: [manufacturer-authored B0292 datasheet and drawing](https://www.uctronics.com/download/Amazon/B0292_8MP_IMX219_Autofocus_USB_Camera_Datasheet.pdf#page=4),
linked through Arducam's [official selection guide](https://docs.arducam.com/UVC-Camera/USB2-UVC-Camera-Kit/Specs-and-Selection-Guide/).

## Focus distance, FOV and the 130 mm placeholder

Published focus ranges conflict: the original datasheet specifies 40 mm to
infinity; Arducam's selection guide lists 50 mm to infinity; the current product
table names **B0292-1 Standard** and specifies **100 mm to infinity**. Treat
100 mm as the conservative published minimum for B0292-1 planning, subject to
checking the actual unit. None of these sources establishes the distance datum
or guarantees performance for the supplied strip and lighting.

The original datasheet and current B0292-1 table both give nominal FOV of
60 degrees horizontal, 47 degrees vertical and 72 degrees diagonal. A 130 mm
**optical working distance** exceeds the current stated minimum. It is not
equivalent to a 130 mm roof/PCB mounting height: lens projection and the optical
reference plane remain unknown. Keep height adjustable until the actual camera
can focus sharply across the strip and reference patches. Align the strip's long
axis with the image's wider axis; verify framing at the actual output mode,
because mode cropping and close-focus framing were not established here.

For planning only, the pinhole estimate `field = 2 * distance * tan(FOV / 2)`
gives approximately 150 x 113 mm at a 130 mm optical working distance with those
60/47-degree angles. This is an optical estimate, not a measured fit. Leave margin
around the strip/reference target and confirm the real close-focus image before
setting roof height. The 20 mm printed spacer allows an initial height increase
without reprinting the whole hood.

Do not substitute **B029202 Upgraded** dimensions: its current table specifies a
32 x 32 x 1.6 mm board and different 61/50/75-degree H/V/D FOV.

Source: [current Arducam product/revision table](https://www.arducam.com/arducam-usb-autofocus-imx219-b0292.html),
[original optical specifications](https://www.uctronics.com/download/Amazon/B0292_8MP_IMX219_Autofocus_USB_Camera_Datasheet.pdf#page=3)
and the official selection guide above.

## Exposure, white balance and focus locking

The current B0292-1 table advertises auto/manual exposure, white balance and
focus. That is not proof of the controls, ranges or persistence on an older
B0292. The original datasheet's Windows screenshot shows exposure and white
balance controls but a greyed focus row. Arducam's product note says example
programs reset focus on exit/power-off. Do not promise a persistent focus lock.

Before colour work, enumerate the connected unit's V4L2 controls and output
formats; choose supported manual exposure, white balance and focus settings,
then read them back and verify their behaviour in captured test frames. Reapply
and check settings after reopening/reconnecting. Linux defines these controls,
including an optional 3A lock, but their presence on B0292 is not established by
the generic API. A single successful write is not verification of a locked ISP.

Sources: [Arducam product note](https://www.arducam.com/blog/product/arducam-usb-autofocus-imx219-b0292/),
[Arducam Linux UVC guide](https://docs.arducam.com/UVC-Camera/USB2-UVC-Camera-Kit/Quick-Start-Guide/Linux/)
and [Linux camera-control reference](https://www.kernel.org/doc/html/latest/userspace-api/media/v4l/ext-ctrls-camera.html).
