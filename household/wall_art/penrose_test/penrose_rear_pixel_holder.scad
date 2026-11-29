// Separate rear covers for the EXISTING 110 mm, 45 mm deep test frames.
// No changes to the black frames or white optical inserts. All units mm.
part = 0; // 0: both covers; 1: hole-fit samples; 2: wide cover; 3: thin cover
hole_diameter = 12.3; // provisional: choose after testing the samples
side = 110;
cover_inset = 2.65;
cover_thickness = 1.6;
mount_web = 1.0;
flange_relief_diameter = 18;
$fn = 96;

function long_diag(a) = 2*side*cos(a/2);
function short_diag(a) = 2*side*sin(a/2);
module outline(a) {
    polygon([[-long_diag(a)/2,0], [0,-short_diag(a)/2],
             [long_diag(a)/2,0], [0,short_diag(a)/2]]);
}
module pixel_hole(d, thickness) {
    translate([0,0,-0.1]) cylinder(d=d,h=thickness+0.2);
    // Rear-side relief leaves a 1 mm web for the pixel's moulded flanges.
    translate([0,0,mount_web])
        cylinder(d=flange_relief_diameter,h=thickness+0.1);
}
module cover(a) {
    difference() {
        linear_extrude(cover_thickness)
            offset(delta=-cover_inset) outline(a);
        pixel_hole(hole_diameter,cover_thickness);
        // Open cable exits aligned with those in the existing frame/liner.
        for (sign=[-1,1])
            translate([sign*long_diag(a)/4,sign*short_diag(a)/4,-0.1])
                rotate([0,0,-a/2])
                    translate([-5.25,-6,0]) cube([10.5,12,cover_thickness+0.2]);
    }
}
module fit_sample(d) {
    difference() {
        cube([24,34,mount_web]);
        translate([12,12,-0.1]) cylinder(d=d,h=mount_web+0.2);
    }
    translate([12,28,mount_web])
        linear_extrude(0.4)
            text(str(d),size=4,halign="center",valign="center");
}
if (part == 0) {
    translate([long_diag(36)/2,short_diag(72)/2,0]) cover(72);
    translate([long_diag(36)/2,short_diag(72)+12+short_diag(36)/2,0]) cover(36);
} else if (part == 1) {
    for (i=[0:2]) translate([i*28,0,0]) fit_sample([12.0,12.3,12.6][i]);
} else if (part == 2) {
    translate([long_diag(72)/2,short_diag(72)/2,0]) cover(72);
} else if (part == 3) {
    translate([long_diag(36)/2,short_diag(36)/2,0]) cover(36);
}
