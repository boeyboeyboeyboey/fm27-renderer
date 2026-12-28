"""Turns the people file from prepare_crowd_people.py into what Unreal needs. Writes into the out folder:
crowd_people.json: the meshes of the six people (three levels of detail each) and a table of the clips (name, first row, frame count, seconds).
T_CrowdPeople_Moves.png: 16 bits per channel. Every corner is in every frame, and the last two rows of each band hold its properties.
T_CrowdPeople_Normals.png: the normal of each corner.
T_CrowdPeople_Detail.png: the faces and folds of the CC0 textures.

Run it with Python, not Blender:
python bake_crowd_people.py [people.npz] [packs folder] [out folder]
All three arguments are optional. Defaults: people.npz in E:/Projects/fm27-renderer/assets/generated/crowd_people, the packs in
E:/Projects/fm27-renderer/assets/third_party/makehuman/unpacked, and the out folder E:/Projects/fm27-renderer/assets/generated/crowd_people.
The textures are CC0 from https://static.makehumancommunity.org/assets/assetpacks.html: the packs makehuman_system_assets, shirts01,
pants01, hair01, poses01 and unpacked, next to each other in the packs folder.
"""
import json
import os
import struct
import sys
import zlib

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import crowd_moves

DEFAULT_PEOPLE = "E:/Projects/fm27-renderer/assets/generated/crowd_people/people.npz"
DEFAULT_PACKS = "E:/Projects/fm27-renderer/assets/third_party/makehuman/unpacked"
DEFAULT_OUT = "E:/Projects/fm27-renderer/assets/generated/crowd_people"

Image.MAX_IMAGE_PIXELS = None

WIDE = 2048         # width of the moves picture in pixels; corners fill it band by band
RANGE = 440.0       # the moves are stored as +/- RANGE / 2 centimetres
TILE = 256          # size of one part's tile in the detail picture
# where each part's tile sits in the 2 by 2 detail picture (x, y)
SPOT = {"head": (0, 0), "top": (1, 0), "legs": (0, 1), "hair": (1, 1)}
# value per part that goes into the material's second row of properties
PART_V = {"legs": 0.08, "shoes": 0.08, "top": 0.38, "seat": 0.02, "forearm": 0.68, "head": 0.68, "neck": 0.68, "hands": 0.68, "hair": 0.85}
# a forearm corner counts as top and a neck corner as head when normals are worked out, so they share a vertex group
SHARED_KIND = {"forearm": "top", "neck": "head"}
KIND_CODE = {kind: code for code, kind in enumerate(PART_V)}
LUMINANCE = np.array([0.2126, 0.7152, 0.0722])


def write_png_chunk(kind, data):
    """One PNG chunk: its length, type, data and the CRC of type and data."""
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)


def write_png16(path, pixels):
    """Writes a 16 bits per channel RGBA PNG from an array of shape (height, width, 4) of uint16 values."""
    height, width, _ = pixels.shape
    # every scanline starts with filter type 0 (no filter)
    raw = b"".join(b"\0" + pixels[y].astype(">u2").tobytes() for y in range(height))
    header = struct.pack(">IIBBBBB", width, height, 16, 6, 0, 0, 0)
    with open(path, "wb") as png:
        png.write(b"\x89PNG\r\n\x1a\n" + write_png_chunk(b"IHDR", header) + write_png_chunk(b"IDAT", zlib.compress(raw, 6))
                  + write_png_chunk(b"IEND", b""))


def srgb_to_linear(values):
    return np.where(values <= 0.04045, values / 12.92, ((values + 0.055) / 1.055) ** 2.4)


def to_unreal(points):
    """Game axes (metres, z up) to Unreal's: x and y swap places and turn their sign, z stays."""
    return np.stack([-points[..., 1], -points[..., 0], points[..., 2]], -1)


def blurred(picture, radius=26, rounds=2):
    """A soft version of a picture of numbers: the mean over a square, taken twice in each direction."""
    for _ in range(rounds):
        for axis in (0, 1):
            padded = np.pad(picture, [(radius + 1, radius) if a == axis else (0, 0) for a in (0, 1)], mode="edge")
            total = np.cumsum(padded, axis, dtype=np.float64)
            size = picture.shape[axis]
            picture = (np.take(total, range(2 * radius + 1, 2 * radius + 1 + size), axis) - np.take(total, range(size), axis)) / (2 * radius + 1)
    return picture


def paint_part_tile(detail, people, t, part, origin_x, origin_y, texture_path):
    """Paints the shading of one texture part into its tile of the detail picture. Returns the function that gives the tile
    position (0 to 1 both ways) of a UV corner of this part."""
    image = np.asarray(Image.open(texture_path).convert("RGB").resize((2048, 2048), Image.LANCZOS), np.float32) / 255
    image = srgb_to_linear(image)
    triangles = []
    for lod in range(3):
        in_part = people[f"{t}_{lod}_p"] == part
        corners = people[f"{t}_{lod}_uv"][in_part] % 1.0
        if part == "head":
            # the face and the scalp, not the neck and the mouth
            corners = corners[(corners[:, :, 0].min(1) > 0.60) & (corners[:, :, 1].min(1) > 0.14) & (corners[:, :, 1].max(1) < 0.86)]
        triangles.append(corners[(corners.max(1) - corners.min(1)).max(1) < 0.5])
    triangles = np.concatenate(triangles)
    uv = triangles.reshape(-1, 2)
    u0, v0 = np.maximum(uv.min(0) - 0.004, 0)
    u1, v1 = np.minimum(uv.max(0) + 0.004, 1)
    size = image.shape[0] - 1
    x0, x1 = int(u0 * size), int(np.ceil(u1 * size)) + 1
    y0, y1 = int((1 - v1) * size), int(np.ceil((1 - v0) * size)) + 1
    crop = image[y0:y1, x0:x1]
    mask = Image.new("L", (x1 - x0, y1 - y0), 0)
    draw = ImageDraw.Draw(mask)
    for triangle in triangles:
        draw.polygon([(float(u * size - x0), float((1 - v) * size - y0)) for u, v in triangle], fill=255)
    inside = np.asarray(mask) > 0
    # the mask grown by 4 pixels: inside it the shading is halved, outside it the tile is grey
    near_edge = np.asarray(mask.filter(ImageFilter.MaxFilter(9))) > 0
    lum = crop @ LUMINANCE
    if part == "top":
        # Prints and stripes would come back on hundreds of fans in the same place: only the soft folds stay, and a hint of seams and buttons
        cloth = np.median(lum[inside])
        if (np.abs(lum[inside] / cloth - 1) < 0.4).mean() > 0.6:        # one colour with a print on it, not stripes
            lum = np.clip(lum, 0.6 * cloth, 1.12 * cloth)
        soft = blurred(np.where(inside, lum, 0.0)) / np.maximum(blurred(inside.astype(np.float32)), 1e-3)
        lum = np.where(inside, soft + 0.12 * (lum - soft), soft)
    mid = np.median(lum[inside]) + 0.004
    shade = np.repeat((lum / mid)[..., None], 3, 2)
    if part == "head":
        # the skin of the face counts as 1
        face_pixels = crop[inside]
        face_lum = lum[inside]
        face = np.median(face_pixels[face_lum > np.percentile(face_lum, 55)], 0)
        shade = 0.45 * np.repeat((lum / (face @ LUMINANCE))[..., None], 3, 2) + 0.55 * crop / face
    else:
        shade = 1 + (shade - 1) * (0.8 if part == "hair" else 0.7)
    shade = np.where(near_edge[..., None], shade * 0.5, 0.5).clip(0, 1).astype(np.float32)
    tile_size = TILE - 6
    shade = np.stack(
        [np.asarray(Image.fromarray(shade[..., channel]).resize((tile_size, tile_size), Image.LANCZOS)) for channel in range(3)], 2).clip(0, 1)
    detail[origin_y:origin_y + TILE, origin_x:origin_x + TILE] = np.pad(shade, ((3, 3), (3, 3), (0, 0)), mode="edge")

    def to_tile(corner):
        u = min(max((corner[0] % 1 - u0) / (u1 - u0), 0), 1)
        v = min(max((v1 - corner[1] % 1) / (v1 - v0), 0), 1)
        return ((origin_x + 3 + u * tile_size) / detail.shape[1], (origin_y + 3 + v * tile_size) / detail.shape[0])

    return to_tile


def build_corners(vertices, weights, faces, face_parts, face_uvs, bone_index, chin, to_tile, grey):
    """Gives each corner a number. A corner is a vertex with its kind (forearm, neck, ...) and its tile position, so a vertex
    can have several corners. The simplest version keeps the picture only on the face: no one sees folds from that far, and without
    the seams it has a fifth fewer corners. Returns {corner key: number} and the triangles as lists of corner numbers."""
    forearm_weight = (weights[:, bone_index["lowerarm_l"]] + weights[:, bone_index["lowerarm_r"]]
                      + weights[:, bone_index["hand_l"]] + weights[:, bone_index["hand_r"]])
    keys = {}
    triangles = []
    for face, part, uvs in zip(faces, face_parts, face_uvs):
        part = str(part)
        kind = part
        if part == "top" and forearm_weight[face].mean() > 0.5:
            kind = "forearm"
        if part == "head" and vertices[face][:, 2].mean() < chin:
            kind = "neck"
        triangle = []
        for vertex, uv in zip(face, uvs):
            tile_position = to_tile[part](uv) if part in to_tile and kind != "neck" else grey
            key = (int(vertex), kind, round(tile_position[0], 4), round(tile_position[1], 4))
            triangle.append(keys.setdefault(key, len(keys)))
        triangles.append(triangle)
    return keys, triangles


def pose_corners(body, table, rows, bone_index, vertices, weights, faces, corner_vertex, group_of_corner, triangles):
    """Position and normal of every corner in every frame of every clip, in Unreal's centimetres.
    Returns two arrays of shape (frames, corners, 3)."""
    count = len(corner_vertex)
    positions = np.zeros((rows - 2, count, 3))
    normals = np.zeros((rows - 2, count, 3))
    for _, first_row, frame_count, _, moment_fn in table:
        for k in range(frame_count):
            turns, hips = moment_fn(body, k / frame_count)
            places = body.place(turns, hips)
            posed = np.zeros_like(vertices)
            for bone, bi in bone_index.items():
                w = weights[:, bi:bi + 1]
                if w.max() <= 0:
                    continue
                q = bone if bone in places else "pelvis"
                posed += w * ((vertices - body.head[q]) @ turns[q].T + places[q])
            scaled = to_unreal(posed) * 100
            positions[first_row + k] = scaled[corner_vertex]
            # face normals, summed per vertex group, then turned to unit length pointing outwards
            face_normals = np.cross(scaled[faces[:, 1]] - scaled[faces[:, 0]], scaled[faces[:, 2]] - scaled[faces[:, 0]])
            group_normals = np.zeros((group_of_corner.max() + 1, 3))
            for c in range(3):
                np.add.at(group_normals, group_of_corner[triangles[:, c]], face_normals)
            group_normals = -group_normals
            group_normals /= np.linalg.norm(group_normals, axis=1, keepdims=True) + 1e-9
            normals[first_row + k] = group_normals[group_of_corner]
    return positions, normals


def seat():
    """A plain seat with a back, in Unreal's centimetres: corners, normals, triangles. The stands of most grounds are smooth, with seats only
    painted on, so from close by the people sat on air. A fan looks along +x, his hips are 55 cm above the floor."""
    boxes = [((-23, -21, 40), (20, 21, 43)), ((-27, -21, 43), (-24, 21, 82)), ((-14, -4, 0), (-6, 4, 40))]      # pan, back, post
    corners, normals, triangles = [], [], []
    for low, high in boxes:
        ends = np.array([low, high], float)
        for axis in range(3):
            for side in (0, 1):
                u, v = (axis + 1) % 3, (axis + 2) % 3
                quad = np.zeros((4, 3))
                quad[:, axis] = ends[side, axis]
                quad[:, u], quad[:, v] = ends[[0, 1, 1, 0], u], ends[[0, 0, 1, 1], v]
                first = len(corners)
                corners.extend(quad)
                normals.extend([np.eye(3)[axis] * (2 * side - 1)] * 4)
                # same way round as the people: seen from outside, clockwise
                order = (0, 2, 1, 0, 3, 2) if side else (0, 1, 2, 0, 2, 3)
                triangles += [[first + order[k] for k in range(3)], [first + order[k] for k in range(3, 6)]]
    return np.array(corners), np.array(normals), np.array(triangles)


def corner_attributes(corners, vertices, body, waist, ymid, top):
    """Two rows of numbers per corner for the material. First row: (sleeve, vertex index parity, height, where).
    Second row: (u, v, part value, 0). The sleeve, height and where values follow the part rules below."""
    first_row = np.zeros((len(corners), 4))
    second_row = np.zeros((len(corners), 4))
    for j, (vertex, kind, u, v) in enumerate(corners):
        x, y, z = vertices[vertex]
        sleeve = where = 0.0
        height = 0.0
        part_value = PART_V[kind]
        if kind == "forearm":
            sleeve, where = 1, -1
        elif kind == "hands":
            where = -1
        elif kind == "neck":
            where = 1
        elif kind == "head" and z > top - 0.045:
            height, part_value = np.clip((z - (top - 0.115)) / 0.115, 0, 1), PART_V["hair"]     # the scalp, where the hair has gaps
        elif kind == "head":
            sleeve = np.clip((ymid - y) / 0.07 + 0.45, 0, 1)
        elif kind == "top":
            near_centre_line = abs(x) < 0.06 and y < body.head["spine_03"][1] - 0.02
            where = 1.0 if near_centre_line and z > waist + 0.08 else 0.0
        elif kind == "hair":
            height = np.clip((z - (top - 0.115)) / 0.115, -1, 1)
            height = max(height, 0.0) if height > -0.05 else -1
        first_row[j] = (sleeve, vertex % 2, height, where)
        second_row[j] = (u, v, part_value, 0)
    return first_row, second_row


def bake(people_path=DEFAULT_PEOPLE, packs=DEFAULT_PACKS, out_folder=DEFAULT_OUT, name="CrowdPeople", more=None):
    """more: other clips for the same people (a function of crowd_moves.Moves, see bake_crowd_flags.py). They get pictures of their own, in
    which every corner has the same column and band and is measured from the same shape at rest, so the meshes serve both."""
    out_folder = out_folder.rstrip("/") + "/"
    people = np.load(people_path, allow_pickle=True)
    info = json.loads(str(people["info"]))

    # one row of the moves picture per frame: each clip takes its frame count of rows, in clip order
    table = []
    row = 0
    moves_of_all = crowd_moves.Moves(packs)
    usual = moves_of_all.clips()
    at_rest = [("rest", 0, 1, 1.0, usual["idle"][0][2])]
    for clip_name, entries in (more(moves_of_all) if more else usual).items():
        for frame_count, seconds, moment_fn in entries:
            table.append((clip_name, row, frame_count, seconds, moment_fn))
            row += frame_count
    rows = row + 2
    detail = np.full((2 * 2 * TILE, 4 * 2 * TILE, 3), 0.5, np.float32)
    meshes = []
    blocks = []
    col = 0
    band = 0
    cur = []
    for t, p in enumerate(info):
        origin_x = (t % 4) * 2 * TILE
        origin_y = (t // 4) * 2 * TILE
        to_tile = {}
        faces0 = people[f"{t}_0_f"]
        parts0 = people[f"{t}_0_p"]
        for part, (spot_x, spot_y) in SPOT.items():
            if part not in p["tex"]:
                continue
            to_tile[part] = paint_part_tile(detail, people, t, part, origin_x + spot_x * TILE, origin_y + spot_y * TILE, p["tex"][part])
        # the lower right corner of the hair tile stays grey
        detail[origin_y + 2 * TILE - 6:origin_y + 2 * TILE, origin_x + 2 * TILE - 6:origin_x + 2 * TILE] = 0.5
        grey = ((origin_x + 2 * TILE - 3) / detail.shape[1], (origin_y + 2 * TILE - 3) / detail.shape[0])

        body = crowd_moves.Body(p["bones"])
        names = p["names"]
        bone_index = {name: i for i, name in enumerate(names)}
        head_vertices = people[f"{t}_0_v"][np.unique(faces0[parts0 == "head"])]
        top = max(head_vertices[:, 2].max(), people[f"{t}_0_v"][np.unique(faces0[parts0 == "hair"])][:, 2].max())
        chin = top - 0.228
        ymid = head_vertices[head_vertices[:, 2] > top - 0.14][:, 1].mean()
        lods = []
        for lod in range(3):
            vertices, weights, faces, face_parts, face_uvs = [people[f"{t}_{lod}_{key}"] for key in ("v", "w", "f", "p", "uv")]
            # The waistband goes in a little, or it shows through the hem of the shirt
            band_corners = np.unique(faces[face_parts == "legs"])
            band_corners = band_corners[vertices[band_corners][:, 2] > p["waist"] - 0.08]
            middle = vertices[band_corners][:, :2].mean(0)
            vertices[band_corners, :2] = middle + (vertices[band_corners, :2] - middle) * 0.88
            keys, triangles = build_corners(vertices, weights, faces, face_parts, face_uvs, bone_index, chin,
                                            to_tile if lod < 2 else {part: to_tile[part] for part in ("head",) if part in to_tile}, grey)
            corners = list(keys)
            count = len(corners)
            if col + count + 72 > WIDE:         # 72: room for the seat
                blocks.append(cur)
                cur = []
                band += 1
                col = 0
            # corners that share a vertex and a kind (after SHARED_KIND) get one group, so their normals are summed together
            group_keys = np.array([[corner[0], KIND_CODE[SHARED_KIND.get(corner[1], corner[1])]] for corner in corners],
                                  dtype=np.int64).reshape(-1, 2)
            _, group_of_corner = np.unique(group_keys, axis=0, return_inverse=True)
            group_of_corner = group_of_corner.reshape(-1)
            corner_triangles = np.array(triangles)
            corner_vertex = np.array([corner[0] for corner in corners])
            positions, normals = pose_corners(body, table, rows, bone_index, vertices, weights, faces, corner_vertex, group_of_corner,
                                              corner_triangles)
            first_rows, second_rows = corner_attributes(corners, vertices, body, p["waist"], ymid, top)
            if lod < 2:
                places, faces_of_seat, seat_triangles = seat()
                corner_triangles = np.concatenate([corner_triangles, seat_triangles + count])
                positions = np.concatenate([positions, np.repeat(places[None], rows - 2, 0)], 1)
                normals = np.concatenate([normals, np.repeat(faces_of_seat[None], rows - 2, 0)], 1)
                first_rows = np.concatenate([first_rows, np.zeros((len(places), 4))])
                second_rows = np.concatenate([second_rows, np.tile([grey[0], grey[1], PART_V["seat"], 0], (len(places), 1))])
                count += len(places)
            rest = positions[0].copy()
            if more:
                rest[:len(corners)] = pose_corners(body, at_rest, 3, bone_index, vertices, weights, faces, corner_vertex, group_of_corner,
                                                   np.array(triangles))[0][0]
            cur.append((col, positions - rest, normals, first_rows, second_rows))
            lods.append(dict(band=band, column=col, count=count, rest=np.round(rest, 3).tolist(), triangles=corner_triangles.tolist()))
            col += count
        meshes.append(dict(name=p["name"], lods=lods))
        print(p["name"], [(q["count"], len(q["triangles"]), q["band"]) for q in lods])
    blocks.append(cur)

    height = rows * len(blocks)
    moves = np.zeros((height, WIDE, 4))
    normals_picture = np.zeros((height, WIDE, 3))
    moves[..., 3] = 1
    normals_picture[..., 2] = 1
    worst = 0
    for b, items in enumerate(blocks):
        for c, d, n, a1, a2 in items:
            width = d.shape[1]
            worst = max(worst, np.abs(d).max())
            moves[b * rows:b * rows + rows - 2, c:c + width, :3] = d / RANGE + 0.5
            normals_picture[b * rows:b * rows + rows - 2, c:c + width] = n
            moves[b * rows + rows - 2, c:c + width] = a1 * 0.5 + 0.5
            moves[b * rows + rows - 1, c:c + width] = a2
    write_png16(out_folder + f"T_{name}_Moves.png", (moves.clip(0, 1) * 65535 + 0.5).astype(np.uint16))
    Image.fromarray(((normals_picture * 0.5 + 0.5).clip(0, 1) * 255 + 0.5).astype(np.uint8)).save(out_folder + f"T_{name}_Normals.png")
    if not more:
        Image.fromarray((detail * 255 + 0.5).astype(np.uint8)).save(out_folder + "T_CrowdPeople_Detail.png")
    summary = dict(rows=rows, bands=len(blocks), height=height, width=WIDE, range=RANGE,
                   clips=[entry[:4] for entry in table], meshes=meshes)
    if not more:
        with open(out_folder + "crowd_people.json", "w") as summary_file:
            json.dump(summary, summary_file)
    print("bands", len(blocks), "height", height, "largest move", round(worst, 1), "cm of", RANGE / 2)
    return summary


if __name__ == "__main__":
    bake(*sys.argv[1:4])
