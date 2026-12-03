"""Resolve official versioned ingress images into immutable containerd digests."""
import json
import re
import subprocess


def main():
    images=['quay.io/metallb/controller:v0.16.2','quay.io/metallb/speaker:v0.16.2']
    operations=[]
    for image in images:
        result=subprocess.run(['k3s','ctr','images','pull',image],capture_output=True,
                              text=True,timeout=240)
        operations.append({'image':image,'code':result.returncode,
                           'stdout':result.stdout,'stderr':result.stderr})
        if result.returncode:raise RuntimeError('Official ingress image pull failed')
    listing=subprocess.run(['k3s','ctr','images','list'],capture_output=True,
                           text=True,timeout=15,check=True).stdout
    pins={}
    for image in images:
        rows=[line.split() for line in listing.splitlines() if line.split() and line.split()[0]==image]
        if len(rows)!=1 or not re.fullmatch('sha256:[0-9a-f]{64}',rows[0][2]):
            raise RuntimeError('Image descriptor digest could not be verified')
        pins[image]=image.rsplit(':',1)[0]+'@'+rows[0][2]
    print(json.dumps({'pins':pins,'operations':operations}))


if __name__=='__main__':main()
