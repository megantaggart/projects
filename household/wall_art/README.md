# Mathematical wall art

Pattern studies and printable Penrose lighting prototypes for two wall panels:
1,200 x 1,200 mm and 2,000 x 1,200 mm.

## Concepts

- [Pattern comparison](concepts.html): interactive Penrose, Hilbert and Sierpinski studies.
- [Penrose concept image](penrose-concept.png).

## Penrose lighting prototypes

The [penrose_test](penrose_test/) folder keeps editable OpenSCAD sources,
millimetre-scale STL exports, print and assembly notes, previews and pixel
reference images together.

The current direction is the [V3 sideways LED design](penrose_side_mount_v3/README.md):
a shallow back tray with wiring grooves and sideways LED clips, a separate white
diffuser/liner and a removable black front frame. The first geometry is 23.8 mm
deep, containing the LED and wiring within that depth. Print the small clip-fit
coupons before a complete tile; physical fit and light spread remain to be tested.

[SOLID_BACK_V2.txt](penrose_test/SOLID_BACK_V2.txt) describes the earlier 45 mm
housing with a rear-facing pixel mount. Its LED body and wiring required extra
space behind the backing board, so it is superseded for the shallow panel design.
The older white inserts and rear-mounted parts are not V3 assembly parts.

The original open-backed black frames and separate rear covers are superseded.
Their sources, exports and notes remain here as design history and for the pixel
fit samples. [PRINT_BLACK_FIRST.txt](penrose_test/PRINT_BLACK_FIRST.txt) and
[REAR_PIXEL_HOLDER.txt](penrose_test/REAR_PIXEL_HOLDER.txt) identify these earlier
parts.

These are optical and fit prototypes. Clip retention, wire clearances, front fit
and light distribution still need physical trials before making full wall panels.
