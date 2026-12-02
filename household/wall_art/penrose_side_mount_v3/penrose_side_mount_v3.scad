// V3 shallow Penrose tile: LED and wiring stay inside the tile, parallel to back.
// Units: mm. Prototype fits/optics require a physical trial before panel batches.
// part 0 back; 1 white diffuser/liner; 2 front frame; 3 three clip-fit coupons;
// 4 assembly; 5 exploded preview; 6 cutaway preview; 7 white-card cutting SVG.
part = 0;
rhomb_angle = 72; // 72 wide, 36 thin; both keep the existing 110 mm side length.
side = 110;

back_t = 2.0;
wall = 2.4;
clip_bore = 12.15; // Physical samples: 12.0 tight, 12.3 slightly loose.
clip_web = 1.0;    // Same groove engagement thickness as earlier fit samples.
clip_radial_wall = 2.0;
clip_base_clearance = 1.2;
tail_support_bore = 12.6; // PROVISIONAL body clearance; test with the actual pixel.
tail_support_x = -16;

// Catalogue reference shows 33 mm length and 11.5 mm body diameter.
// Flange size and position below are illustrative envelopes, not measurements.
led_length = 33;
led_body_d = 11.5;
led_tip_from_clip = 12.5;
led_flange_envelope_d = 14;

wire_width = 8;
wire_groove_depth = 1.2; // Blind grooves leave 0.8 mm back skin, no rear wires.
wire_exit_top = 7;
diffuser_t = 0.8;
liner_t = 0.8;
fit_clearance = 0.3;
reflector_t = 0.6; // Space for card; thinner card does not increase outside depth.
clip_to_diffuser_gap = 2;
front_t = 1.6;
front_border = 4.8;
front_pilot_d = 1.7; // Prototype M2 pilot; clear/ream for actual material/screws.
front_clearance_d = 2.3;
front_head_d = 4.4; // 90-degree recess for an M2 flat-head screw; verify hardware.
front_pilot_depth = 7;
boss_r = 4;
front_pad_r = 5.3;
board_clearance_d = 4.2;
eps = 0.02;
$fn = 72;

R = side*cos(rhomb_angle/2);
S = side*sin(rhomb_angle/2);
clip_r = clip_bore/2 + clip_radial_wall;
axis_z = back_t + clip_base_clearance + clip_r;
highest_mount = axis_z + max(clip_r, led_flange_envelope_d/2);
total_depth = ceil((highest_mount + clip_to_diffuser_gap + diffuser_t + front_t)/0.2)*0.2;
tray_h = total_depth-front_t;
diffuser_bottom = tray_h-diffuser_t;
liner_h = tray_h-back_t-reflector_t;
wire_lane_y = min(18,S*0.52);
wire_tail_x = -min(32,R*0.36);
front_points = [[R*0.78,0],[-R*0.78,0],[0,S*0.78],[0,-S*0.78]];

assert(rhomb_angle == 36 || rhomb_angle == 72, "Choose a 36 or 72 degree rhomb.");
assert(back_t > wire_groove_depth, "Cable grooves must leave an intact back skin.");
assert(diffuser_bottom > highest_mount, "Clip/LED must clear the diffuser.");
assert(liner_h > diffuser_t, "White liner needs positive height.");

echo(part=part, angle=rhomb_angle, outer_mm=[2*R,2*S,total_depth],
     led_axis_z=axis_z, clip_bore_mm=clip_bore,
     clip_diffuser_clearance_mm=diffuser_bottom-highest_mount,
     remaining_back_skin_mm=back_t-wire_groove_depth);

module outline(inset=0) {
    offset(delta=-inset) polygon([[-R,0],[0,-S],[R,0],[0,S]]);
}
module rounded_path(points, width) {
    for (i=[0:len(points)-2]) hull() {
        translate(points[i]) circle(d=width);
        translate(points[i+1]) circle(d=width);
    }
}
function port(sx,sy) = [sx*R/2,sy*S/2];
function normal(sx,sy) = [sx*S/side,sy*R/side];
function plus(a,b,k=1) = [a[0]+k*b[0],a[1]+k*b[1]];

module wire_tracks_2d(width=wire_width) {
    for (sx=[-1,1],sy=[-1,1]) {
        p=port(sx,sy); n=normal(sx,sy);
        rounded_path([[wire_tail_x,0],[wire_tail_x,sy*wire_lane_y],
                      [sx>0 ? 20 : wire_tail_x,sy*wire_lane_y],
                      p,plus(p,n,6)],width);
    }
}
module port_cuts_2d(width=wire_width) {
    for (sx=[-1,1],sy=[-1,1]) {
        p=port(sx,sy); n=normal(sx,sy);
        rounded_path([plus(p,n,-9),plus(p,n,6)],width);
    }
}

// Plate normal is X; its circular opening and LED axis are parallel to the back.
// The top is open so the silicone pixel can press into the groove sideways.
module horizontal_clip(bore=clip_bore, web=clip_web, grip=true) {
    outer_r=bore/2+clip_radial_wall;
    translate([-web/2,0,axis_z]) rotate([90,0,90]) linear_extrude(web)
        difference() {
            union() {
                circle(r=outer_r);
                translate([-outer_r,back_t-axis_z-eps])
                    square([2*outer_r,axis_z-back_t+eps]);
            }
            circle(d=bore);
            if (grip) {
                // Flared entry; silicone/printed flex must be tested on coupons.
                mouth=bore*0.80;
                polygon([[-mouth/2,0],[mouth/2,0],
                         [outer_r+1,outer_r+1],[-outer_r-1,outer_r+1]]);
            } else {
                // Rear support is an open lower saddle, not another snap ring.
                translate([-outer_r-1,0]) square([2*outer_r+2,outer_r+1]);
            }
        }
}
module led_mounts(bore=clip_bore) {
    horizontal_clip(bore);
    translate([tail_support_x,0,0]) horizontal_clip(tail_support_bore,1.6,false);
}

module back_tray() {
    difference() {
        union() {
            linear_extrude(back_t) outline();
            linear_extrude(tray_h) difference() { outline(); outline(wall); }
            // Internal ledge supports the white front flush with the wall top.
            translate([0,0,diffuser_bottom-0.8]) linear_extrude(0.8)
                difference() { outline(wall-eps); outline(wall+1.6); }
            for (p=front_points) translate([p[0],p[1],back_t-eps])
                cylinder(r=boss_r,h=tray_h-back_t+eps);
            led_mounts();
        }
        translate([0,0,back_t-wire_groove_depth])
            linear_extrude(wire_groove_depth+eps) wire_tracks_2d();
        translate([0,0,back_t-wire_groove_depth])
            linear_extrude(wire_exit_top-back_t+wire_groove_depth)
                port_cuts_2d();
        // These two holes attach the tray to a backing board; no central LED hole.
        for (sx=[-1,1]) translate([sx*R*0.50,0,-eps])
            cylinder(d=board_clearance_d,h=back_t+2*eps);
        for (p=front_points) translate([p[0],p[1],tray_h-front_pilot_depth])
            cylinder(d=front_pilot_d,h=front_pilot_depth+eps);
    }
}

module insert_outline() {
    difference() {
        outline(wall+fit_clearance);
        for (p=front_points) translate(p) circle(r=boss_r+0.35);
    }
}
// Print face down: uninterrupted 0.8 mm diffuser with short white liner walls up.
module white_front() {
    difference() {
        union() {
            linear_extrude(diffuser_t) insert_outline();
            linear_extrude(liner_h) difference() {
                insert_outline();
                outline(wall+fit_clearance+liner_t);
            }
        }
        // When inverted into the tray, these clear the four low wiring exits.
        translate([0,0,tray_h-wire_exit_top])
            linear_extrude(wire_exit_top+eps) port_cuts_2d(wire_width+0.6);
    }
}
module front_shape() {
    intersection() {
        outline();
        union() {
            difference() { outline(); outline(front_border); }
            for (p=front_points) hull() {
                translate(p) circle(r=front_pad_r);
                translate([p[0]*0.94/0.78,p[1]*0.94/0.78]) circle(r=front_pad_r);
            }
        }
    }
}
module front_frame() {
    difference() {
        linear_extrude(front_t) front_shape();
        for (p=front_points) translate([p[0],p[1],-eps])
            cylinder(d=front_clearance_d,h=front_t+2*eps);
        for (p=front_points)
            translate([p[0],p[1],front_t-(front_head_d-front_clearance_d)/2])
                cylinder(d1=front_clearance_d,d2=front_head_d+2*eps,
                         h=(front_head_d-front_clearance_d)/2+eps);
    }
}

module card_template() {
    difference() {
        outline(wall+fit_clearance+liner_t+0.3);
        wire_tracks_2d(wire_width+1);
        for (p=front_points) translate(p) circle(r=boss_r+0.5);
        for (sx=[-1,1]) translate([sx*R*0.50,0]) circle(d=9);
        // Keep card clear of both clip bases and their upright webs.
        translate([-clip_web/2-0.5,-clip_r-0.5]) square([clip_web+1,2*clip_r+1]);
        translate([tail_support_x-1.3,-tail_support_bore/2-clip_radial_wall-0.5])
            square([2.6,tail_support_bore+2*clip_radial_wall+1]);
    }
}

module coupon(bore) {
    difference() {
        union() {
            translate([-30,-14,0]) cube([52,28,back_t]);
            led_mounts(bore);
            translate([14,-10,back_t-eps]) linear_extrude(0.4+eps)
                text(str(bore),size=2.7,halign="center",valign="center");
        }
        translate([-30,-wire_width/2,back_t-wire_groove_depth])
            cube([9,wire_width,wire_groove_depth+eps]);
    }
}
module fit_coupons() {
    for (i=[0:2]) translate([0,i*35,0]) coupon([12.0,12.15,12.3][i]);
}

// Visual envelope only: the wire bend and moulded flanges need physical checking.
module led_proxy() {
    color([0.12,0.55,0.28]) translate([led_tip_from_clip-led_length,0,axis_z])
        rotate([0,90,0]) cylinder(d=led_body_d,h=led_length-7);
    color([0.95,0.95,0.82]) translate([led_tip_from_clip-7,0,axis_z])
        rotate([0,90,0]) cylinder(d=9.5,h=7);
    for (x=[-1.8,1.8]) color([0.12,0.55,0.28])
        translate([x-0.4,0,axis_z]) rotate([0,90,0])
            cylinder(d=led_flange_envelope_d,h=0.8);
    for (y=[-2.5,0,2.5]) color([0.25,0.42,0.24]) hull() {
        translate([led_tip_from_clip-led_length,y,axis_z]) sphere(d=1.6);
        translate([wire_tail_x,y,back_t+2]) sphere(d=1.6);
    }
}
module assembly(explode=0) {
    color([0.13,0.14,0.16]) back_tray();
    color([0.88,0.87,0.81]) translate([0,0,back_t+0.03])
        linear_extrude(reflector_t) card_template();
    led_proxy();
    color([0.96,0.96,0.96]) translate([0,0,tray_h+explode]) mirror([0,0,1]) white_front();
    color([0.13,0.14,0.16]) translate([0,0,tray_h+2*explode]) front_frame();
}

if (part == 0) back_tray();
else if (part == 1) white_front();
else if (part == 2) front_frame();
else if (part == 3) fit_coupons();
else if (part == 4) assembly();
else if (part == 5) assembly(30);
else if (part == 6) intersection() {
    assembly();
    translate([-R-5,0,-1]) cube([2*R+10,S+10,total_depth+2]);
}
else if (part == 7) card_template();
