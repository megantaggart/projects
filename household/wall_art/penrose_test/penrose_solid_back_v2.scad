// V2: one-piece black light box, integral structural back and board screw holes.
// Print BACK DOWN, open front up. The original white optical inserts still fit.
// Millimetres. part 0: wide box; 1: thin box; 2: wide white floor; 3: thin floor;
// part 4: short wide-box print-start/fit test (NOT a complete light box).
// part 5: both white reflector floors, laid out for a 220 mm bed.
part = 0;
side = 110;
depth = 45;
wall = 2.4;
back_thickness = 2.4;
pixel_hole = 12.15; // user chose midpoint: 12.0 mm tight; 12.3 mm slightly loose
pixel_web = 1.0;
pixel_relief = 18;
board_screw_clearance = 4.2;
floor_thickness = 0.6;
$fn = 96;

function long_diag(a) = 2*side*cos(a/2);
function short_diag(a) = 2*side*sin(a/2);
function mount_x(a) = 0.45*long_diag(a)/2;
module outline(a) {
    polygon([[-long_diag(a)/2,0], [0,-short_diag(a)/2],
             [long_diag(a)/2,0], [0,short_diag(a)/2]]);
}
module back_openings(a, h) {
    // Pixel inserted from behind; the front relief exposes its retaining flange.
    translate([0,0,-0.1]) cylinder(d=pixel_hole,h=h+0.2);
    translate([0,0,pixel_web]) cylinder(d=pixel_relief,h=h+0.1);
    for (sign=[-1,1])
        translate([sign*mount_x(a),0,-0.1])
            cylinder(d=board_screw_clearance,h=h+0.2);
}
module box(a, h=depth) {
    difference() {
        linear_extrude(h) outline(a);
        translate([0,0,back_thickness])
            linear_extrude(h+0.1) offset(delta=-wall) outline(a);
        back_openings(a,h);
    }
}
module reflector_floor(a) {
    difference() {
        linear_extrude(floor_thickness) offset(delta=-2.65) outline(a);
        translate([0,0,-0.1]) cylinder(d=pixel_relief,h=1);
        for (sign=[-1,1])
            translate([sign*mount_x(a),0,-0.1]) cylinder(d=9,h=1);
    }
}
module located(a) {
    translate([long_diag(a)/2,short_diag(a)/2,0]) children();
}
if (part == 0) located(72) box(72);
else if (part == 1) located(36) box(36);
else if (part == 2) located(72) reflector_floor(72);
else if (part == 3) located(36) reflector_floor(36);
else if (part == 4) located(72) box(72,6);
else if (part == 5) {
    translate([long_diag(36)/2,short_diag(72)/2,0]) reflector_floor(72);
    translate([long_diag(36)/2,short_diag(72)+12+short_diag(36)/2,0]) reflector_floor(36);
}
