# Flip-over gate cover

First-fit prototype from the supplied photographs and approximate dimensions.
The STL is in millimetres and already placed roof-down for printing.

| Feature | Dimension |
|---|---:|
| Inside width | 33 mm (32 mm measured + 1 mm total allowance) |
| Overall length | 150 mm (70 + 8 + 70 + 2 mm allowance) |
| Cheek depth below roof | 60 mm |
| Roof and cheek thickness | 4 mm |
| Outside width | 41 mm |
| Overall height | 64 mm |
| Pivot hole diameter | 4.5 mm, assumed for 4 mm screw shanks |
| Pivot centre | 12 mm from rear end, 12 mm below roof underside |
| Roof starts | 26 mm from rear end to give pivot clearance |

The two long cheeks straddle both housings. The roof covers the join; the ends
and bottom are open. With the gate closed, drop the cover over both housings.
Lift it up to release the moving gate. There are no springs or catches.

Fit the pivot end to the stationary housing. Use one screw through each cheek
into opposite sides of that SAME fixed housing, on a common axis. Do not attach
one pivot to each half of the gate. The screws are hardware, not printed parts.
Use washers and leave the cover free to turn; do not clamp it against the housing.
Hole size and mounting positions are assumptions, not measurements from the photos.
The plastic housing contains existing mechanisms: inspect it before choosing screw
positions and lengths. This model does not establish suitable screw engagement.

Dry-fit before drilling: check the 33 mm opening, the height of both housings,
clearance at the tension wheel, and the full lifting movement. The rear upper
corners can sweep about 5 mm behind the rear end while lifting, so leave that
space clear of the wheel. Keep the roof above the top of the housings, without
forcing it down. This prototype has not been physically fitted or load-tested.

Suggested starting print settings: PETG, 0.2 mm layers, 5 perimeters, 30–40% infill.
Print the broad roof flat on the bed, cheeks upwards. No supports should be needed;
small horizontal pivot holes may need clearing with a drill. Use your filament's
normal temperature profile. Check the actual fit and holding action after printing.

Edit gate_flip_latch.scad in OpenSCAD to change dimensions. The included Node script
regenerates and validates the supplied fixed-size STL without external packages;
its dimensions are defined separately at the top of that script.
