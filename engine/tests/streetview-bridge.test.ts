// SPDX-License-Identifier: MIT
import test from 'node:test'
import assert from 'node:assert/strict'
import {forward,wave} from '../src/kernel/math'
import {postcard} from '../src/app/entry'
import {
  buildHereFragment,
  mapYawToCompassDeg,
  mapYawToEngineYaw,
  parseTeleportPayload,
  poseChanged,
  prepareActorForTeleport,
  verticalToHorizontalFovDeg,
  worldDirToMapYawPitch,
  type StreetviewPose,
  type TeleportPrepWorld,
} from '../src/app/streetviewBridge'
import type {Cmd,Transition} from '../src/kernel/protocol'

const angleDiffDeg=(a:number,b:number)=>((a-b+540)%360+360)%360-180

test('cardinal and diagonal directions round-trip between mapYaw, compassDeg, engineYaw and worldDir',()=>{
  const cases:[name:string,mapYaw:number,compass:number,dir:[number,number,number]][]=[
    ['East',0,90,[1,0,0]],
    ['Northeast',45,45,[Math.SQRT1_2,0,-Math.SQRT1_2]],
    ['North',90,0,[0,0,-1]],
    ['Northwest',135,315,[-Math.SQRT1_2,0,-Math.SQRT1_2]],
    ['West',180,270,[-1,0,0]],
    ['West (-180)',-180,270,[-1,0,0]],
    ['Southwest',-135,225,[-Math.SQRT1_2,0,Math.SQRT1_2]],
    ['South',-90,180,[0,0,1]],
    ['South (270)',270,180,[0,0,1]],
    ['Southeast',-45,135,[Math.SQRT1_2,0,Math.SQRT1_2]],
  ]
  for(const [name,mapYaw,expectedCompass,expectedDir] of cases){
    const compass=mapYawToCompassDeg(mapYaw)
    assert.ok(Math.abs(angleDiffDeg(compass,expectedCompass))<1e-6,`${name}: compass ${compass} vs ${expectedCompass}`)

    const engineYaw=mapYawToEngineYaw(mapYaw)
    const f=forward(engineYaw,0)
    assert.ok(Math.abs(f[0]-expectedDir[0])<1e-6,`${name}: fx ${f[0]} vs ${expectedDir[0]}`)
    assert.ok(Math.abs(f[1]-expectedDir[1])<1e-6,`${name}: fy ${f[1]} vs ${expectedDir[1]}`)
    assert.ok(Math.abs(f[2]-expectedDir[2])<1e-6,`${name}: fz ${f[2]} vs ${expectedDir[2]}`)

    const back=worldDirToMapYawPitch(f)
    assert.ok(Math.abs(angleDiffDeg(back.yaw_deg,mapYaw))<1e-6,`${name}: yaw roundtrip ${back.yaw_deg} vs ${mapYaw}`)
    assert.ok(Math.abs(back.pitch_deg)<1e-6,`${name}: pitch ${back.pitch_deg} vs 0`)
  }
})

test('pitch round-trips accurately from forward(engineYaw, pitch) to worldDirToMapYawPitch',()=>{
  for(const yawDeg of [0,45,90,135,180,-135,-90,-45]){
    const engineYaw=mapYawToEngineYaw(yawDeg)
    for(const pitchDeg of [-45,-12,0,12,35]){
      const f=forward(engineYaw,pitchDeg*Math.PI/180)
      const back=worldDirToMapYawPitch(f)
      assert.ok(Math.abs(angleDiffDeg(back.yaw_deg,yawDeg))<1e-6)
      assert.ok(Math.abs(back.pitch_deg-pitchDeg)<1e-6)
    }
  }
})

test('verticalToHorizontalFovDeg converts vertical FOV and aspect properly',()=>{
  const hfov=verticalToHorizontalFovDeg(90,1)
  assert.ok(Math.abs(hfov-90)<1e-6)
  const wide=verticalToHorizontalFovDeg(54,16/9)
  assert.ok(wide>84&&wide<86,`${wide}`)
})

test('buildHereFragment matches entry.ts postcard() decoding exactly',()=>{
  const frag=buildHereFragment({x:123.4,y:-45.6,yaw_deg:90,season:'autumn',hour:16.5})
  assert.equal(frag,'here_1234_-456_0_2_990')
  const parsed=postcard(frag!)
  assert.ok(parsed)
  assert.equal(parsed.x,123.4)
  assert.equal(parsed.z,45.6)
  assert.ok(Math.abs(wave(parsed.yaw-mapYawToEngineYaw(90)))<1e-6)
  assert.equal(parsed.season,'autumn')
  assert.equal(parsed.hour,16.5)

  // Boundary compass rounding: 90.2 deg CCW -> 359.8 deg compass -> wraps to 0 (not 360)
  const wrapFrag=buildHereFragment({x:0,y:0,yaw_deg:90.2,season:'spring',hour:7})
  assert.equal(wrapFrag,'here_0_0_0_0_450')
  assert.ok(postcard(wrapFrag!))

  // Negative/extreme map bounds accepted by postcard()
  const minFrag=buildHereFragment({x:-1565,y:-797,yaw_deg:0,season:'winter',hour:23.5})
  assert.equal(minFrag,'here_-15650_-7970_90_3_1380')
  assert.ok(postcard(minFrag!))

  const maxFrag=buildHereFragment({x:1565,y:1117,yaw_deg:180,season:'summer',hour:12})
  assert.equal(maxFrag,'here_15650_11170_270_1_720')
  assert.ok(postcard(maxFrag!))

  // Campus perimeter roads (e.g. north to 1218.25 m, south to -843.26 m, east to 1700 m)
  // are accepted and gently clamped to entry.ts postcard() limits
  const northEdge=buildHereFragment({x:120,y:1218.25,yaw_deg:90,season:'spring',hour:10})
  assert.equal(northEdge,'here_1200_11170_0_0_600')
  assert.ok(postcard(northEdge!))

  const southEdge=buildHereFragment({x:-200,y:-843.26,yaw_deg:-90,season:'autumn',hour:15})
  assert.equal(southEdge,'here_-2000_-7970_180_2_900')
  assert.ok(postcard(southEdge!))

  const eastEdge=buildHereFragment({x:1680,y:0,yaw_deg:0})
  assert.equal(eastEdge,'here_15650_0_90_0_600')
  assert.ok(postcard(eastEdge!))

  const westEdge=buildHereFragment({x:-1590,y:0,yaw_deg:180})
  assert.equal(westEdge,'here_-15650_0_270_0_600')
  assert.ok(postcard(westEdge!))

  // Clearly out-of-bounds or invalid inputs remain rejected
  assert.equal(buildHereFragment({x:1700.1,y:0,yaw_deg:0}),undefined)
  assert.equal(buildHereFragment({x:-1600.1,y:0,yaw_deg:0}),undefined)
  assert.equal(buildHereFragment({x:0,y:1300.1,yaw_deg:0}),undefined)
  assert.equal(buildHereFragment({x:0,y:-900.1,yaw_deg:0}),undefined)
  assert.equal(buildHereFragment({x:NaN,y:0,yaw_deg:0}),undefined)
  assert.equal(buildHereFragment({x:Infinity,y:0,yaw_deg:0}),undefined)
})

test('parseTeleportPayload validates bounds, types and optional fields',()=>{
  const ok=parseTeleportPayload({
    type:'wushan.streetview.teleport',
    x:100,
    y:-200,
    yaw_deg:45,
    pitch_deg:10,
    season:'summer',
    hour:14.25,
    first_person:true,
  })
  assert.deepEqual(ok,{
    x:100,
    y:-200,
    yaw_deg:45,
    pitch_deg:10,
    season:'summer',
    hour:14.25,
    first_person:true,
  })

  // Campus perimeter roads outside MAP_* but within TELEPORT_* are accepted
  const northRoad=parseTeleportPayload({
    type:'wushan.streetview.teleport',
    x:120,y:1218.25,yaw_deg:90,
  })
  assert.deepEqual(northRoad,{x:120,y:1218.25,yaw_deg:90})

  const southRoad=parseTeleportPayload({
    type:'wushan.streetview.teleport',
    x:-200,y:-843.26,yaw_deg:-90,
  })
  assert.deepEqual(southRoad,{x:-200,y:-843.26,yaw_deg:-90})

  // Pitch is clamped to world limits
  const clamped=parseTeleportPayload({
    type:'wushan.streetview.teleport',
    x:0,y:0,yaw_deg:0,pitch_deg:90,
  })
  assert.ok(clamped&&clamped.pitch_deg!<65&&clamped.pitch_deg!>64)

  // Invalid type / missing / NaN / Infinity / out-of-bounds
  assert.equal(parseTeleportPayload(null),undefined)
  assert.equal(parseTeleportPayload({type:'other',x:0,y:0,yaw_deg:0}),undefined)
  assert.equal(parseTeleportPayload({type:'wushan.streetview.teleport',x:'0',y:0,yaw_deg:0}),undefined)
  assert.equal(parseTeleportPayload({type:'wushan.streetview.teleport',x:NaN,y:0,yaw_deg:0}),undefined)
  assert.equal(parseTeleportPayload({type:'wushan.streetview.teleport',x:Infinity,y:0,yaw_deg:0}),undefined)
  assert.equal(parseTeleportPayload({type:'wushan.streetview.teleport',x:1701,y:0,yaw_deg:0}),undefined)
  assert.equal(parseTeleportPayload({type:'wushan.streetview.teleport',x:-1601,y:0,yaw_deg:0}),undefined)
  assert.equal(parseTeleportPayload({type:'wushan.streetview.teleport',x:0,y:1301,yaw_deg:0}),undefined)
  assert.equal(parseTeleportPayload({type:'wushan.streetview.teleport',x:0,y:-901,yaw_deg:0}),undefined)
  assert.equal(parseTeleportPayload({type:'wushan.streetview.teleport',x:0,y:0,yaw_deg:0,season:'monsoon'}),undefined)
  assert.equal(parseTeleportPayload({type:'wushan.streetview.teleport',x:0,y:0,yaw_deg:0,hour:25}),undefined)
  assert.equal(parseTeleportPayload({type:'wushan.streetview.teleport',x:0,y:0,yaw_deg:0,first_person:'yes'}),undefined)
})

test('poseChanged detects pitch_deg, fov_deg, yaw_deg and position thresholds',()=>{
  const base:StreetviewPose={
    type:'wushan.streetview.pose',
    x:10,y:20,z:1.6,yaw_deg:90,pitch_deg:-5,fov_deg:75,
  }
  assert.equal(poseChanged(undefined,base),true)
  assert.equal(poseChanged(base,{...base}),false)
  assert.equal(poseChanged(base,{...base,x:10.2,y:20.1,yaw_deg:91.5,pitch_deg:-3.5,fov_deg:76}),false)

  // Pure vertical pitch change (> 1.5 deg) triggers even with zero position/yaw delta
  assert.equal(poseChanged(base,{...base,pitch_deg:-3.4}),true)
  assert.equal(poseChanged(base,{...base,pitch_deg:-6.6}),true)

  // Pure FOV change (> 1.0 deg, e.g. fullscreen/aspect change) triggers
  assert.equal(poseChanged(base,{...base,fov_deg:76.1}),true)
  assert.equal(poseChanged(base,{...base,fov_deg:73.9}),true)

  // Position and yaw (including ±180 wrap)
  assert.equal(poseChanged(base,{...base,x:10.26}),true)
  assert.equal(poseChanged({...base,yaw_deg:179.5},{...base,yaw_deg:-178.9}),true)
  assert.equal(poseChanged({...base,yaw_deg:179.5},{...base,yaw_deg:-179.5}),false)
})

function makeTransition(kind:Transition['kind'],host:string,duration=3):Transition{
  return {
    host,id:host,kind,
    walk:[0,0,0],via:[0,0,0],dock:[0,0,0],
    side:1,yaw:0,initialYaw:0,initialBody:0,initialPitch:0,
    index:1,duration,reversing:false,
  }
}

test('prepareActorForTeleport gracefully exits riding, seating and transitions before teleport',()=>{
  // 1. Free walking: no commands, no extra steps
  {
    const cmds:Cmd[]=[]
    let steps=0
    const w:TeleportPrepWorld={
      actor:{riding:null,seated:null,transition:null},
      run(c){cmds.push(c)},
      step(){steps++},
    }
    prepareActorForTeleport(w)
    assert.deepEqual(cmds,[])
    assert.equal(steps,0)
  }

  // 2. Riding a vehicle: sends dismount and steps dismount transition to completion
  {
    const cmds:Cmd[]=[]
    let steps=0
    const w:TeleportPrepWorld={
      actor:{riding:'bike.taishan.1',seated:null,transition:null},
      run(c){
        cmds.push(c)
        if(c.type==='dismount'){
          w.actor.transition=makeTransition('dismount','bike.taishan.1',3)
        }
      },
      step(){
        steps++
        const t=w.actor.transition
        if(t){
          t.index++
          if(t.index>=t.duration){
            w.actor.transition=null
            w.actor.riding=null
          }
        }
      },
    }
    prepareActorForTeleport(w)
    assert.deepEqual(cmds,[{type:'dismount'}])
    assert.equal(steps,2)
    assert.equal(w.actor.riding,null)
    assert.equal(w.actor.transition,null)
  }

  // 3. Seated on a bench: sends stand and steps stand transition to completion
  {
    const cmds:Cmd[]=[]
    let steps=0
    const w:TeleportPrepWorld={
      actor:{
        riding:null,
        seated:{slot:'bench.1.0',host:'bench.1',yaw:0,height:0.45,depth:0.4},
        transition:null,
      },
      run(c){
        cmds.push(c)
        if(c.type==='stand'){
          w.actor.transition=makeTransition('stand','bench.1',3)
        }
      },
      step(){
        steps++
        const t=w.actor.transition
        if(t){
          t.index++
          if(t.index>=t.duration){
            w.actor.transition=null
            w.actor.seated=null
          }
        }
      },
    }
    prepareActorForTeleport(w)
    assert.deepEqual(cmds,[{type:'stand'}])
    assert.equal(steps,2)
    assert.equal(w.actor.seated,null)
    assert.equal(w.actor.transition,null)
  }

  // 4. Mid-mount transition: sends cancel to reverse and steps until cleared
  {
    const cmds:Cmd[]=[]
    let steps=0
    const w:TeleportPrepWorld={
      actor:{riding:null,seated:null,transition:makeTransition('mount','bike.1',4)},
      run(c){
        cmds.push(c)
        if(c.type==='cancel'&&w.actor.transition){
          w.actor.transition.reversing=true
        }
      },
      step(){
        steps++
        const t=w.actor.transition
        if(t){
          t.index+=t.reversing?-1:1
          if(t.index<=0||t.index>=t.duration)w.actor.transition=null
        }
      },
    }
    prepareActorForTeleport(w)
    assert.deepEqual(cmds,[{type:'cancel'}])
    assert.equal(steps,1)
    assert.equal(w.actor.transition,null)
  }

  // 5. Mid-dismount transition: does not cancel, steps directly to completion
  {
    const cmds:Cmd[]=[]
    let steps=0
    const w:TeleportPrepWorld={
      actor:{riding:'bike.1',seated:null,transition:makeTransition('dismount','bike.1',3)},
      run(c){cmds.push(c)},
      step(){
        steps++
        const t=w.actor.transition
        if(t){
          t.index++
          if(t.index>=t.duration){
            w.actor.transition=null
            w.actor.riding=null
          }
        }
      },
    }
    prepareActorForTeleport(w)
    assert.deepEqual(cmds,[])
    assert.equal(steps,2)
    assert.equal(w.actor.riding,null)
    assert.equal(w.actor.transition,null)
  }

  // 6. Obstructed seat (e.g. moving shuttle where stand defers): falls back and releases reservation
  {
    const cmds:Cmd[]=[]
    const released:string[]=[]
    let ridingFlag=true
    const w:TeleportPrepWorld={
      actor:{
        riding:null,
        seated:{slot:'shuttle.1.0',host:'shuttle.1',yaw:0,height:0.5,depth:0.4},
        transition:null,
      },
      run(c){cmds.push(c)},
      step(){},
      physics:{
        reserve(id,reserved){if(!reserved)released.push(id)},
        setRiding(v){ridingFlag=v},
      },
    }
    prepareActorForTeleport(w)
    assert.deepEqual(cmds,[{type:'stand'}])
    assert.equal(w.actor.seated,null)
    assert.deepEqual(released,['shuttle.1'])
    assert.equal(ridingFlag,false)
  }
})
