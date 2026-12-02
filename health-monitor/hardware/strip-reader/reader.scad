// Modular optical bench prototype, mm. NOT a validated urine-strip reader.
// Defaults are a fit/optics envelope, not dimensions for a named strip/camera.
// part: 0 base, 1 drawer, 2 hood, 3 roof, 4 light brackets, 5 fit coupon,
//       6 assembly preview, 7 original-B0292 plate, 8 height spacer.
// Print no full set before measuring actual hardware.
part = 6;
inner_x = 140;
inner_y = 76;
height = 130;               // roof underside above sample plane (approximate)
wall = 2.4;
floor_t = 3;
clearance = 0.35;
drawer_x = 132;
drawer_y = 64;
drawer_t = 2.4;
strip_length = 120;        // PLACEHOLDER; replace with measured strip envelope
strip_width = 6;           // PLACEHOLDER; not a reagent-pad layout
strip_recess = 0.5;
reference_x = 120;
reference_y = 18;
camera_hole = 24;          // generic optical aperture, not camera screw pattern
camera_slot_pitch = 48;    // own roof-to-adapter interface, NOT camera PCB pitch
camera_slot_travel = 12;
light_mount_pitch = 18;
camera_pcb_pitch = 34;     // original 38x38 B0292 manufacturer's drawing
camera_plate_side = 58;
camera_plate_t = 3;
height_spacer = 20;
$fn = 48;
assert(strip_length + 6 < drawer_x && strip_width + 4 < 20,
       "Strip does not fit the provisional carrier");
assert(inner_x > drawer_x + 2*clearance && inner_y > drawer_y + 2*clearance);
assert(strip_recess < drawer_t - 1);

module rounded_box(x,y,z,r=2) {
    linear_extrude(z) offset(r=r) square([x-2*r,y-2*r],center=true);
}
module slot(length=12,diameter=3.4,z=8) {
    hull() for (x=[-length/2,length/2]) translate([x,0,0]) cylinder(h=z,d=diameter);
}
module base() {
    difference() {
        union() {
            rounded_box(inner_x+2*wall+4,inner_y+2*wall+4,floor_t);
            // Hood alignment rim with an opening for the removable drawer.
            translate([0,0,floor_t]) difference() {
                rounded_box(inner_x+2*wall+2,inner_y+2*wall+2,4);
                translate([0,0,-1]) rounded_box(inner_x+2*wall+2*clearance,
                                               inner_y+2*wall+2*clearance,6);
                translate([-drawer_x/2-1,-inner_y, -1]) cube([drawer_x+2,inner_y,6]);
            }
        }
        for (x=[-1,1],y=[-1,1]) translate([x*(inner_x/2+wall/2),y*(inner_y/2+wall/2),-1])
            cylinder(h=floor_t+2,d=2.7);
    }
}
module drawer() {
    difference() {
        union() {
            rounded_box(drawer_x,drawer_y,drawer_t);
            // A finger tab stays outside the chamber front.
            translate([0,-drawer_y/2-7,0]) rounded_box(28,16,drawer_t,3);
        }
        translate([-strip_length/2,-14-strip_width/2,drawer_t-strip_recess])
            cube([strip_length,strip_width,strip_recess+1]);
        translate([-reference_x/2,4,drawer_t-0.3]) cube([reference_x,reference_y,1.3]);
    }
    // Geometric registration marks, never fake calibration colours.
    for(x=[-drawer_x/2+5,drawer_x/2-5]) translate([x,drawer_y/2-4,drawer_t])
        cylinder(h=0.5,d=2);
}
module hood() {
    difference() {
        union() {
            difference() {
                rounded_box(inner_x+2*wall,inner_y+2*wall,height);
                translate([0,0,-1]) rounded_box(inner_x,inner_y,height+2);
            }
            for(x=[-1,1],y=[-1,1]) translate([x*(inner_x/2-3),y*(inner_y/2-3),height-10])
                cylinder(h=10,d=7);
        }
        // Front loading port: dry sample carrier with removable washable liner.
        translate([-(drawer_x+2*clearance)/2,-inner_y/2-wall-1,-1])
            cube([drawer_x+2*clearance,wall+3,drawer_t+2]);
        for(x=[-1,1],y=[-1,1]) translate([x*(inner_x/2-3),y*(inner_y/2-3),height-11])
            cylinder(h=12,d=2.7);
        // Cable/light bracket ties, above the imaging plane.
        for(y=[-1,1],x=[-light_mount_pitch/2,light_mount_pitch/2]) translate([x,y*(inner_y/2+wall/2),height*0.65])
            rotate([90,0,0]) translate([0,0,-wall-2]) slot(8,3.4,2*wall+4);
    }
}
module roof() {
    difference() {
        rounded_box(inner_x+2*wall,inner_y+2*wall,3);
        translate([0,0,-1]) cylinder(h=5,d=camera_hole);
        for(x=[-1,1],y=[-1,1]) translate([x*camera_slot_pitch/2,y*camera_slot_pitch/2,-1])
            slot(camera_slot_travel,3.4,5);
        for(x=[-1,1],y=[-1,1]) translate([x*(inner_x/2-3),y*(inner_y/2-3),-1])
            cylinder(h=5,d=3.4);
    }
}
module light_bracket() {
    // Cable-tie mount for a separate low-voltage LED/diffuser assembly.
    difference() {
        union() {
            cube([28,12,2.4],center=true);
            translate([0,0,5]) rotate([45,0,0]) cube([28,12,2.4],center=true);
        }
        for(x=[-light_mount_pitch/2,light_mount_pitch/2]) translate([x,0,-5]) cylinder(h=20,d=3.4);
    }
}
module fit_coupon() {
    difference() {
        cube([40,20,5]);
        translate([2,2,2.4]) cube([36,strip_width,4]);
        translate([2,12,2.4]) cube([36,strip_width+2*clearance,4]);
    }
}
module camera_plate() {
    // Original B0292: 38x38 PCB, optical centre at19,19 and34mm hole pitch.
    // PCB holes are nominal2.6mm; this printed plate gives2.8mm clearance.
    // Actual board/component/lens-Z clearance and screw length remain unverified.
    difference() {
        rounded_box(camera_plate_side,camera_plate_side,camera_plate_t);
        translate([0,0,-1]) cylinder(h=camera_plate_t+2,d=camera_hole);
        for(x=[-1,1],y=[-1,1]) {
            translate([x*camera_slot_pitch/2,y*camera_slot_pitch/2,-1])
                cylinder(h=camera_plate_t+2,d=3.4);
            translate([x*camera_pcb_pitch/2,y*camera_pcb_pitch/2,-1])
                cylinder(h=camera_plate_t+2,d=2.8);
        }
    }
}
module spacer() {
    // Optional flat, gasketed ring; raises the same roof/mount without newhood.
    difference() {
        union() {
            difference() {
                rounded_box(inner_x+2*wall,inner_y+2*wall,height_spacer);
                translate([0,0,-1]) rounded_box(inner_x,inner_y,height_spacer+2);
            }
            for(x=[-1,1],y=[-1,1]) translate([x*(inner_x/2-3),y*(inner_y/2-3),0])
                cylinder(h=height_spacer,d=7);
        }
        for(x=[-1,1],y=[-1,1]) translate([x*(inner_x/2-3),y*(inner_y/2-3),-1])
            cylinder(h=height_spacer+2,d=3.4);
    }
}
if(part==0) base();
if(part==1) drawer();
if(part==2) hood();
if(part==3) roof();
if(part==4) for(x=[-20,20]) translate([x,0,1.2]) light_bracket();
if(part==5) fit_coupon();
if(part==7) camera_plate();
if(part==8) spacer();
if(part==6) {
    color("#373b40") base();
    color("#eeeeee") translate([0,0,floor_t+clearance]) drawer();
    color([0.15,0.18,0.2,0.35]) translate([0,0,floor_t]) hood();
    color("#eee8da") for(y=[-1,1]) translate([0,y*(inner_y/2-1.2),floor_t+height*0.65])
        rotate([90*y,0,0]) rotate([0,0,y<0 ? 180 : 0]) light_bracket();
    color("#373b40") translate([0,0,floor_t+height+10]) roof();
    color("#888b8d") translate([0,0,floor_t+height+17]) camera_plate();
}
