"""Builds Assets/Scenes/Warszawa.unity from SampleScene.unity: the Warsaw model instead of Lodz,
scaled x6 under a parent object, and the targets moved onto Warsaw streets.
Usage: python3 -I make_warszawa_scene.py <project folder> <placements.json>
The placements come from a footprint analysis of warszawa.fbx (world x, z per object name)."""
import hashlib, json, os, re, sys

ROOT, PLACE = sys.argv[1], sys.argv[2]
SRC = os.path.join(ROOT, "Assets/Scenes/SampleScene.unity")
DST = os.path.join(ROOT, "Assets/Scenes/Warszawa.unity")
place = json.load(open(PLACE))

LODZ_GUID = "0fa380b6fa7ddbd498cc4595f77d315f"
WARSAW_GUID = hashlib.md5(b"musca-user-view/Assets/Assets/warszawa.fbx").hexdigest()
SCALE = 6.0
CITY_POS = (-140.0, -14.6, -5.0)     # ground (fbx z = 3.0) at y = 3.4 like the Lodz scene
ROOT_GO, ROOT_TR = 919132149155446097, -8679921383154817045
MAP2MODEL_GUID = hashlib.md5(b"musca-user-view/Assets/Scripts/UserViewVisuals/Map2ModelCity.cs").hexdigest()

s = open(SRC, newline="").read().replace("\r\n", "\n")
docs = re.split(r"(?=^--- !u!)", s, flags=re.M)
head, docs = docs[0], docs[1:]


def doc_id(d):
    return int(re.match(r"--- !u!\d+ &(-?\d+)", d).group(1))


out = []
moved = set()
for d in docs:
    i = doc_id(d)
    if i == 1702822473:            # the Lodz city instance -> parent + Warsaw instance
        out.append(f"""--- !u!1 &1847300021
GameObject:
  m_ObjectHideFlags: 0
  m_CorrespondingSourceObject: {{fileID: 0}}
  m_PrefabInstance: {{fileID: 0}}
  m_PrefabAsset: {{fileID: 0}}
  serializedVersion: 6
  m_Component:
  - component: {{fileID: 1847300022}}
  m_Layer: 0
  m_Name: Warszawa City (x6)
  m_TagString: Untagged
  m_Icon: {{fileID: 0}}
  m_NavMeshLayer: 0
  m_StaticEditorFlags: 0
  m_IsActive: 1
--- !u!4 &1847300022
Transform:
  m_ObjectHideFlags: 0
  m_CorrespondingSourceObject: {{fileID: 0}}
  m_PrefabInstance: {{fileID: 0}}
  m_PrefabAsset: {{fileID: 0}}
  m_GameObject: {{fileID: 1847300021}}
  serializedVersion: 2
  m_LocalRotation: {{x: 0, y: 0, z: 0, w: 1}}
  m_LocalPosition: {{x: {CITY_POS[0]}, y: {CITY_POS[1]}, z: {CITY_POS[2]}}}
  m_LocalScale: {{x: {SCALE}, y: {SCALE}, z: {SCALE}}}
  m_ConstrainProportionsScale: 1
  m_Children:
  - {{fileID: 1847300024}}
  m_Father: {{fileID: 0}}
  m_LocalEulerAnglesHint: {{x: 0, y: 0, z: 0}}
--- !u!1001 &1847300023
PrefabInstance:
  m_ObjectHideFlags: 0
  serializedVersion: 2
  m_Modification:
    serializedVersion: 3
    m_TransformParent: {{fileID: 1847300022}}
    m_Modifications:
    - target: {{fileID: {ROOT_GO}, guid: {WARSAW_GUID}, type: 3}}
      propertyPath: m_Name
      value: warszawa
      objectReference: {{fileID: 0}}
    m_RemovedComponents: []
    m_RemovedGameObjects: []
    m_AddedGameObjects: []
    m_AddedComponents: []
  m_SourcePrefab: {{fileID: 100100000, guid: {WARSAW_GUID}, type: 3}}
--- !u!4 &1847300024 stripped
Transform:
  m_CorrespondingSourceObject: {{fileID: {ROOT_TR}, guid: {WARSAW_GUID}, type: 3}}
  m_PrefabInstance: {{fileID: 1847300023}}
  m_PrefabAsset: {{fileID: 0}}
""")
        continue
    if d.startswith("--- !u!1001 "):     # prefab instances: move by name
        m = re.search(r"propertyPath: m_Name\n\s+value: (.*)\n", d)
        name = m.group(1).strip() if m else None
        if name in place:
            for ax in ("x", "z"):
                d, n = re.subn(r"(propertyPath: m_LocalPosition\.%s\n\s+value: )(\S+)" % ax,
                               lambda mm: mm.group(1) + str(place[name][ax]), d)
                assert n == 1, (name, ax)
            moved.add(name)
    if d.startswith("--- !u!1 "):        # plain objects: remember names for their transforms
        pass
    out.append(d)

s = "".join(out)
# plain GameObjects (the cubes): move their Transform
for name, p in place.items():
    if name in moved:
        continue
    m = re.search(r"--- !u!1 &(\d+)\nGameObject:\n(?:  .*\n)*?  m_Name: %s\n" % re.escape(name), s)
    if not m:
        continue
    go = m.group(1)
    tm = re.search(r"(--- !u!4 &\d+\nTransform:\n(?:  .*\n)*?  m_GameObject: \{fileID: %s\}\n(?:  .*\n)*?  m_LocalPosition: \{x: )(\S+)(, y: \S+, z: )(\S+)\}" % go, s)
    assert tm, name
    s = s[:tm.start()] + tm.group(1) + str(p["x"]) + tm.group(3) + str(p["z"]) + "}" + s[tm.end():]
    moved.add(name)
missing = set(place) - moved
assert not missing, missing

# scene roots: the city parent instead of the Lodz instance, plus the Map2ModelCity object
s = s.replace("  - {fileID: 1702822473}\n", "  - {fileID: 1847300022}\n  - {fileID: 1847300032}\n")

# component settings
def set_fields(script_class, fields):
    global s
    pat = r"(  m_EditorClassIdentifier: Assembly-CSharp::%s\n)" % script_class
    add = "".join(f"  {k}: {v}\n" for k, v in fields)
    s, n = re.subn(pat, lambda mm: mm.group(1) + add, s)
    assert n == 1, script_class

set_fields("DroneTrainingBridge", [("cityRootName", "warszawa")])
set_fields("UserViewVisuals", [
    ("cityRootName", "warszawa"), ("groundPixelsPerUnit", 2.5), ("groundGrainSize", 2.5),
    ("pavementWidth", 1.2), ("groundRaysPerUnit", 0.8), ("squareDistance", 4.5), ("minStreetGap", 1.5),
    ("parksReachWalls", 1), ("floorHeight", 0.6), ("roofTileSize", 6), ("roadTileSize", 5), ("treeMaxWidth", 15)])

s = s.replace("--- !u!1660057539 &9223372036854775807", f"""--- !u!1 &1847300031
GameObject:
  m_ObjectHideFlags: 0
  m_CorrespondingSourceObject: {{fileID: 0}}
  m_PrefabInstance: {{fileID: 0}}
  m_PrefabAsset: {{fileID: 0}}
  serializedVersion: 6
  m_Component:
  - component: {{fileID: 1847300032}}
  - component: {{fileID: 1847300033}}
  m_Layer: 0
  m_Name: Map2ModelCity
  m_TagString: Untagged
  m_Icon: {{fileID: 0}}
  m_NavMeshLayer: 0
  m_StaticEditorFlags: 0
  m_IsActive: 1
--- !u!4 &1847300032
Transform:
  m_ObjectHideFlags: 0
  m_CorrespondingSourceObject: {{fileID: 0}}
  m_PrefabInstance: {{fileID: 0}}
  m_PrefabAsset: {{fileID: 0}}
  m_GameObject: {{fileID: 1847300031}}
  serializedVersion: 2
  m_LocalRotation: {{x: 0, y: 0, z: 0, w: 1}}
  m_LocalPosition: {{x: 0, y: 0, z: 0}}
  m_LocalScale: {{x: 1, y: 1, z: 1}}
  m_ConstrainProportionsScale: 0
  m_Children: []
  m_Father: {{fileID: 0}}
  m_LocalEulerAnglesHint: {{x: 0, y: 0, z: 0}}
--- !u!114 &1847300033
MonoBehaviour:
  m_ObjectHideFlags: 0
  m_CorrespondingSourceObject: {{fileID: 0}}
  m_PrefabInstance: {{fileID: 0}}
  m_PrefabAsset: {{fileID: 0}}
  m_GameObject: {{fileID: 1847300031}}
  m_Enabled: 1
  m_EditorHideFlags: 0
  m_Script: {{fileID: 11500000, guid: {MAP2MODEL_GUID}, type: 3}}
  m_Name: 
  m_EditorClassIdentifier: Assembly-CSharp::Map2ModelCity
  cityRoot: {{fileID: 0}}
  cityRootName: warszawa
  flattenRoads: 1
  roadLift: 0.08
  treeMaxWidth: 15
--- !u!1660057539 &9223372036854775807""")
assert "1702822473" not in s and LODZ_GUID not in s
open(DST, "w", newline="").write((head + s).replace("\n", "\r\n"))
scene_guid = hashlib.md5(b"musca-user-view/Assets/Scenes/Warszawa.unity").hexdigest()
open(DST + ".meta", "w", newline="").write(
    f"fileFormatVersion: 2\r\nguid: {scene_guid}\r\nDefaultImporter:\r\n  externalObjects: {{}}\r\n  userData: \r\n"
    "  assetBundleName: \r\n  assetBundleVariant: \r\n")
print("wrote", DST, "moved", len(moved))
