# Shallow Penrose tile: sideways LED, V3

V3 keeps the LED axis parallel to the backing and routes its wires inside the
tile. It replaces the 45 mm V2 arrangement with its rear-projecting LED. This is
a fit and lighting prototype; test one tile before producing panel quantities.

Each tile has three main printed parts:

1. A **black back tray** with an integral top-open neck clip, rear body saddle,
   blind wire grooves and four sidewall wiring exits.
2. A **white diffuser and liner**, printed as one part. The white walls line the
   cavity and have notches that clear the wiring exits.
3. A **black removable front frame**, retained by four M2 flat-head countersunk
   screws in printed pilot bosses.

The LED and wires need no central hole or projection behind the tray. Two
clearance holes through its floor attach it to a separate mounting board.

## Dimensions and what is established

| Item | Current value and basis |
|---|---|
| Rhomb side | 110 mm, retained from the earlier prototypes |
| Wide tile footprint | Approximately 177.984 x 129.313 mm |
| Thin tile footprint | Approximately 209.232 x 67.984 mm |
| Printed tile depth | **23.8 mm**, excluding mounting-board thickness |
| Back tray / front frame | 22.2 mm / 1.6 mm high |
| Back floor / outer walls | 2.0 mm / 2.4 mm |
| Wire grooves | 8 mm wide, 1.2 mm deep; 0.8 mm back skin remains |
| Diffuser / liner wall thickness | 0.8 mm / 0.8 mm; optical performance untested |
| Neck clip bore / web | 12.15 mm / 1.0 mm |
| Earlier physical hole samples | 12.0 mm tight; 12.3 mm slightly loose |
| Rear body saddle bore | 12.6 mm, provisional |
| LED reference dimensions | Catalogue image: 33 mm length, 11.5 mm labelled diameter |
| Flange envelope in preview | 14 mm diameter, illustrative rather than measured |

The previous hole samples informed the neck bore. They do **not** establish
the insertion force or retention of this open C-clip. Its flared entry is
narrower than the bore; the real silicone pixel and printed clip must flex
enough to seat without damage. The LED tip, flange
positions, tail saddle fit and wire bends shown in previews are provisional.

The 23.8 mm depth is derived from the current clip envelope and clearances,
not a fixed final requirement. Change it if the real pixel, wire routing or
lighting trial needs more room. The supplied previews illustrate placement;
they are not measurements of the actual LED or evidence of even illumination.

## First print: the clip samples

Print **[sideways_clip_fit_samples_v3.stl](sideways_clip_fit_samples_v3.stl)**
first, in the intended black tray material. It contains three separate labelled
coupons with 12.0, 12.15 and 12.3 mm neck bores, each with the provisional tail
saddle. Print as exported, flat bases down, at 100% scale in millimetres.

With the pixel unpowered, support the thin clip web and gently seat the neck
from above. Check that its moulded groove engages, the body rests in the saddle,
and removal is possible without cracking the print or damaging the silicone.
Do not force a poor fit. Compare retention and inspect for stress marks. Check
the real wire exit direction and bend before choosing a bore and printing a tray.
If a different bore is chosen, update `clip_bore` in the source and rebuild.

Use an appropriate profile for the actual filament and printer. Material types
have not been recorded, so this project does not prescribe temperatures or
provide printer-specific G-code. A 0.20 mm layer height is a useful initial
choice for the 0.8 mm diffuser; inspect the slicer preview for thin walls, clip
overhangs and the remaining back skin before printing.

The current printer loading is **white in slots 1 and 4; black in slots 2 and 3**.
Choose the slot that matches the intended material/profile. The parts are
separate single-colour prints; no combined multicolour job is supplied.

## Print files and orientation

| Part | Wide rhomb | Thin rhomb | Colour and orientation |
|---|---|---|---|
| Back tray | [wide_back_v3.stl](wide_back_v3.stl) | [thin_back_v3.stl](thin_back_v3.stl) | Black; flat back on bed, cavity and clips up |
| Diffuser and liner | [wide_diffuser_v3.stl](wide_diffuser_v3.stl) | [thin_diffuser_v3.stl](thin_diffuser_v3.stl) | White; broad diffuser face on bed, liner walls up |
| Front frame | [wide_front_frame_v3.stl](wide_front_frame_v3.stl) | [thin_front_frame_v3.stl](thin_front_frame_v3.stl) | Black; flat underside on bed, countersinks up |

All files are exported in their print orientation, in millimetres. Start with
one wide tile after the clip test passes. Verify bed clearance and the slicer's
first layer before printing; inspect adhesion and the small upright clips.

## Assembly and trial

1. Dry-fit the white insert and front frame to the empty tray. The insert's
   smooth face points outwards; its white liner walls point into the cavity.
   Confirm that the four liner notches align with the tray's wiring exits.
2. If mounting for the trial, use the tray's two 4.2 mm clearance holes and
   suitable board screws. Choose screw lengths for the actual board. Keep
   heads clear of the LED, wiring and diffuser; do not distort the 2 mm floor.
3. Add matt white card as a reflector if wanted. The optional full-size cutting
   templates are [wide_card_template.svg](wide_card_template.svg) and
   [thin_card_template.svg](thin_card_template.svg). Print/cut at 100% scale and
   verify a known dimension. Keep their cutouts open around the clips, screws
   and wire grooves. The design reserves 0.6 mm for card; thinner card is fine.
4. Seat the unpowered pixel in the tested neck clip and rear saddle. Route its
   wires along the floor and through the required side exits. Check the actual
   bend radius and avoid tension on the body. The grooves are only 1.2 mm deep:
   thicker wires can sit proud and must still clear the white liner and card.
5. Lower the white insert into the tray, diffuser face outwards. Check that it
   seats on its ledge without pressing the LED, flanges or wires. Check each
   used exit with the insert in place; do not trap cables under the liner.
6. Fit the black front frame using four **M2 flat-head countersunk screws**.
   The frame has 2.3 mm clearance holes and nominal 90-degree, 4.4 mm top-diameter
   recesses. Verify the actual head angle and diameter fit flush. The tray has
   1.7 mm pilot holes, 7 mm deep: select engagement for the printed material,
   clear the pilots if needed, and avoid bottoming out or overtightening.
7. Run a lighting trial before making more tiles. Check brightness, hotspots,
   dark areas, light leaks, diffuser thickness and the visible frame. Check
   clip retention and cable clearance again after assembling and removing the
   front. The sideways LED may illuminate the opposite wall strongly; an
   internal reflector, baffle or another optical change may still be needed.

The front is removable for these trials. No light uniformity, clip durability,
final panel attachment or long-term material performance has been established.

## Source, previews and validation

[penrose_side_mount_v3.scad](penrose_side_mount_v3.scad) is the editable source.
`rhomb_angle=72` selects wide and `36` selects thin. Its `part` selectors are
0 back tray, 1 diffuser/liner, 2 front frame, 3 clip coupons, 4 assembly,
5 exploded view, 6 cutaway and 7 card template.

From this folder, with Node.js and OpenSCAD installed, run:

```text
node build.cjs --previews
```

Set `OPENSCAD` to the executable path if needed. The build exports all seven
STLs, both card templates and the optional previews. Preview images:
[back tray](wide_back_preview.png), [exploded assembly](wide_exploded_preview.png)
and [cutaway](wide_cutaway_preview.png).

Mesh checks passed for all seven STL exports: watertight manifold meshes with
positive volumes; the coupon file contains three separate components. Geometric
checks found no gross assembly interference, confirmed clearance at the wiring
ports and liner, and confirmed the 0.8 mm skin beneath the grooves. These checks
do not replace the clip, cable-routing and optical trials above.
