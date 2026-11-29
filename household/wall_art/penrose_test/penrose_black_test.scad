// Penrose lighting test frames. Millimetres. Open backs face upwards for printing.
// Optical/fit prototypes, not the finished panel's mounting or joining system.
side = 110;
depth = 45;
wall = 2.4;
front_border = 4.8;
front_lip = 1.2;
wire_width = 10;
wire_height = 9;
gap = 12;

function long_diag(a) = 2*side*cos(a/2);
function short_diag(a) = 2*side*sin(a/2);

module outline(a) {
    polygon([[-long_diag(a)/2,0], [0,-short_diag(a)/2],
             [long_diag(a)/2,0], [0,short_diag(a)/2]]);
}

module frame(a) {
    difference() {
        linear_extrude(depth) outline(a);
        // Recess takes a white insert, fitted from the open rear after printing.
        translate([0,0,front_lip])
            linear_extrude(depth)
                offset(delta=-wall) outline(a);
        // Smaller front aperture leaves a ledge supporting the white insert.
        translate([0,0,-0.1])
            linear_extrude(front_lip+0.2)
                offset(delta=-front_border) outline(a);
        // Two open-topped cable notches in opposite side walls; no bridging.
        for (sign=[-1,1])
            translate([sign*long_diag(a)/4,sign*short_diag(a)/4,
                       depth-wire_height])
                rotate([0,0,-a/2])
                    translate([-wire_width/2,-6,0])
                        cube([wire_width,12,wire_height+0.1]);
    }
}

// Separate, non-overlapping parts in a single print-ready STL.
translate([long_diag(36)/2,short_diag(72)/2,0]) frame(72);
translate([long_diag(36)/2,short_diag(72)+gap+short_diag(36)/2,0]) frame(36);
