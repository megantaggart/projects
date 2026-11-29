// Simple flip-over dog-gate latch. Units: mm.
// Closed orientation: X along the two housings, Y across, Z upwards.
// Open ends and underside. Two screws on the FIXED housing form one pivot axis.
inside_width = 33;       // measured 32 + 1 total clearance
length = 150;            // 70 + 8 + 70 + 2 end allowance
drop = 60;               // cheek depth below underside of roof
wall = 4;
pivot_x = 12;            // from the rear end of the cover
pivot_below_top = 12;
pivot_hole = 4.5;        // assumed 4 mm screw shank; adjust to your hardware
roof_start = 26;         // relief needed for the roof to swing clear
print_orientation = true;
$fn = 64;

module latch() {
    difference() {
        union() {
            translate([0,-wall,-drop]) cube([length,wall,drop]);
            translate([0,inside_width,-drop]) cube([length,wall,drop]);
            translate([roof_start,-wall,0])
                cube([length-roof_start,inside_width+2*wall,wall]);
        }
        translate([pivot_x,-wall-1,-pivot_below_top])
            rotate([-90,0,0]) cylinder(d=pivot_hole,h=inside_width+2*wall+2);
    }
}

// Roof on the bed, cheeks upwards: no supports needed.
if (print_orientation) translate([0,inside_width+wall,wall]) rotate([180,0,0]) latch();
else latch();
