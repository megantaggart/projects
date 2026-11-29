// Fits the existing 110 mm black Penrose test frames. Millimetres.
// White optical inserts only; LED retention is a separate rear part.
part = 0; // 0: both inserts; 1: thickness samples; 2: one wide-rhomb insert
side = 110;
frame_wall = 2.4;
fit_clearance = 0.25; // normal clearance at each edge
diffuser_thickness = 0.8;
liner_wall = 0.8;
insert_height = 42;
frame_front_lip = 1.2;
frame_wire_notch_z = 36;
gap = 12;

function long_diag(a) = 2*side*cos(a/2);
function short_diag(a) = 2*side*sin(a/2);
module outline(a) {
    polygon([[-long_diag(a)/2,0], [0,-short_diag(a)/2],
             [long_diag(a)/2,0], [0,short_diag(a)/2]]);
}
module inset(a, extra=0) {
    offset(delta=-(frame_wall+fit_clearance+extra)) outline(a);
}
module white_insert(a) {
    difference() {
        union() {
            // Continuous front diffuser, printed flat against the bed.
            linear_extrude(diffuser_thickness) inset(a);
            // White cavity walls reflect light instead of the black housing.
            linear_extrude(insert_height)
                difference() { inset(a); inset(a,liner_wall); }
        }
        // Align cable notches with the existing black housing.
        for (sign=[-1,1])
            translate([sign*long_diag(a)/4,sign*short_diag(a)/4,
                       frame_wire_notch_z-frame_front_lip-0.2])
                rotate([0,0,-a/2])
                    translate([-5.25,-6,0]) cube([10.5,12,12]);
    }
}
module coupon(t) {
    // 30 x 30 mm illuminated patch, with the thickness on a solid label tab.
    cube([30,30,t]);
    translate([0,30,0]) cube([30,10,1.6]);
    translate([15,35,1.6])
        linear_extrude(0.4)
            text(str(t," mm"),size=4,halign="center",valign="center");
}
if (part == 0) {
    translate([long_diag(36)/2,short_diag(72)/2,0]) white_insert(72);
    translate([long_diag(36)/2,short_diag(72)+gap+short_diag(36)/2,0]) white_insert(36);
} else if (part == 1) {
    for (i=[0:2]) translate([i*36,0,0]) coupon([0.6,0.8,1.2][i]);
} else if (part == 2) {
    translate([long_diag(72)/2,short_diag(72)/2,0]) white_insert(72);
}
