#!/usr/bin/env python3
"""Generate the typed Dart API client (models + dio API classes) from the backend's OpenAPI.

Pure Python standard library: no Java, no openapi-generator JAR. Covers exactly the subset of
OpenAPI 3.1 that FastAPI/Pydantic emit for the Kioku backend (objects, enums, arrays, maps,
``anyOf [X, null]``, uuid/date-time strings, JSON / multipart / SSE bodies) and fails loudly on
anything else, so a backend change that needs generator support is noticed instead of silently
producing ``dynamic``.

    python3 tool/gen_client.py            # (re)write lib/core/api/generated/
    python3 tool/gen_client.py --check    # exit 1 if the committed output is out of date

Input: ``openapi/kioku.openapi.json`` (exported from the backend by ``make app-openapi``).
Output is passed through ``dart format`` so it is byte-stable.
"""

from __future__ import annotations

import argparse
import json
import keyword
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

APP_DIR = Path(__file__).resolve().parent.parent
SPEC = APP_DIR / "openapi" / "kioku.openapi.json"
OUT_DIR = APP_DIR / "lib" / "core" / "api" / "generated"

HEADER = """\
// dart format width=100
// GENERATED CODE - DO NOT MODIFY BY HAND.
// Source: openapi/kioku.openapi.json. Regenerate with `make app-client`
// (tool/gen_client.py).
//
// ignore_for_file: type=lint
"""

# Schemas that only exist to document FastAPI's default error shape (the backend replaces it
# with ErrorBody, see backend/app/api/errors.py) are skipped.
SKIP_SCHEMAS = {"HTTPValidationError", "ValidationError"}

DART_RESERVED = {
    "abstract", "as", "assert", "async", "await", "break", "case", "catch", "class", "const",
    "continue", "default", "deferred", "do", "dynamic", "else", "enum", "export", "extends",
    "extension", "external", "factory", "false", "final", "finally", "for", "get", "if",
    "implements", "import", "in", "interface", "is", "late", "library", "mixin", "new", "null",
    "on", "operator", "part", "required", "rethrow", "return", "set", "show", "static", "super",
    "switch", "sync", "this", "throw", "true", "try", "typedef", "var", "void", "while", "with",
    "yield", "hashCode", "runtimeType", "toString", "noSuchMethod",
}


class GenError(Exception):
    pass


def camel(name: str, upper: bool = False) -> str:
    parts = [p for p in re.split(r"[^0-9a-zA-Z]+", name) if p]
    if not parts:
        raise GenError(f"cannot make an identifier from {name!r}")
    out = parts[0].lower() if not upper else parts[0][:1].upper() + parts[0][1:]
    for p in parts[1:]:
        out += p[:1].upper() + p[1:]
    if out[0].isdigit():
        out = "v" + out
    if out in DART_RESERVED or keyword.iskeyword(out):
        out += "_"
    return out


def dstr(value: Any) -> str:
    """A Dart single-quoted string literal."""
    s = str(value).replace("\\", "\\\\").replace("'", "\\'").replace("$", "\\$")
    return f"'{s}'"


def doc_comment(text: Optional[str], indent: str = "  ") -> str:
    if not text:
        return ""
    lines = [ln.rstrip() for ln in text.strip().splitlines()]
    return "".join(f"{indent}/// {ln}".rstrip() + "\n" for ln in lines)


# ---------------------------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------------------------


class DType:
    """A Dart type plus how to convert it from/to JSON."""

    def __init__(self, name: str, decode: str, encode: str, *, nullable: bool = False) -> None:
        # decode/encode are templates with {v} for the JSON value / Dart value.
        self.name = name
        self.decode_t = decode
        self.encode_t = encode
        self.nullable = nullable

    @property
    def dart(self) -> str:
        return self.name + ("?" if self.nullable else "")

    def as_nullable(self) -> "DType":
        return DType(self.name, self.decode_t, self.encode_t, nullable=True)

    def decode(self, v: str) -> str:
        if self.name == "Object":
            return v if self.nullable else f"{v} as Object"
        expr = self.decode_t.format(v=v)
        if self.nullable:
            return f"{v} == null ? null : {expr}"
        return expr

    def encode(self, v: str) -> str:
        """Dart value -> JSON value. ``v`` may be a field (no promotion), hence the ``!``."""
        if self.encode_t == "{v}":
            return v
        if self.nullable:
            return f"{v} == null ? null : {self.encode_t.format(v=v + '!')}"
        return self.encode_t.format(v=v)

    def non_null(self) -> "DType":
        return DType(self.name, self.decode_t, self.encode_t)


def schema_ref_name(ref: str) -> str:
    prefix = "#/components/schemas/"
    if not ref.startswith(prefix):
        raise GenError(f"unsupported $ref {ref}")
    return ref[len(prefix):]


class Generator:
    def __init__(self, spec: Dict[str, Any]) -> None:
        self.spec = spec
        self.schemas: Dict[str, Any] = spec.get("components", {}).get("schemas", {})
        self.enums = {n for n, s in self.schemas.items() if "enum" in s}
        # Multipart form bodies become method parameters, not models.
        self.form_bodies = {
            schema_ref_name(media["schema"]["$ref"])
            for item in spec.get("paths", {}).values()
            for op in item.values()
            if isinstance(op, dict)
            for ctype, media in op.get("requestBody", {}).get("content", {}).items()
            if ctype == "multipart/form-data"
        }

    # --- type mapping ------------------------------------------------------------------------

    def dtype(self, s: Dict[str, Any], ctx: str) -> DType:
        if "$ref" in s:
            name = schema_ref_name(s["$ref"])
            if name in self.enums:
                return DType(name, name + ".fromJson({v} as String)", "{v}.toJson()")
            return DType(name, name + ".fromJson({v} as Map<String, dynamic>)", "{v}.toJson()")
        if "anyOf" in s:
            variants = [v for v in s["anyOf"] if v.get("type") != "null"]
            has_null = len(variants) != len(s["anyOf"])
            if len(variants) == 1:
                t = self.dtype(variants[0], ctx)
                return t.as_nullable() if has_null else t
            if all(v.get("type") in ("string", "integer") for v in variants):
                return DType("Object", "{v} as Object", "{v}", nullable=has_null)
            raise GenError(f"{ctx}: unsupported anyOf {s['anyOf']}")
        if "allOf" in s and len(s["allOf"]) == 1:
            return self.dtype(s["allOf"][0], ctx)
        if "enum" in s:
            # Inline (unnamed) enum: a plain String; named enums get a Dart enum.
            if s.get("type") != "string":
                raise GenError(f"{ctx}: inline non-string enum not supported")
            return DType("String", "{v} as String", "{v}")
        t = s.get("type")
        fmt = s.get("format")
        if t == "string":
            if "const" in s:
                return DType("String", "{v} as String", "{v}")
            if fmt == "date-time":
                return DType("DateTime", "DateTime.parse({v} as String)", "{v}.toUtc().toIso8601String()")
            if fmt == "binary":
                return DType("MultipartFile", "{v} as MultipartFile", "{v}")
            return DType("String", "{v} as String", "{v}")
        if t == "integer":
            return DType("int", "({v} as num).toInt()", "{v}")
        if t == "number":
            return DType("double", "({v} as num).toDouble()", "{v}")
        if t == "boolean":
            return DType("bool", "{v} as bool", "{v}")
        if t == "array":
            item = self.dtype(s.get("items", {}), ctx + "[]")
            dec = f"({{v}} as List<dynamic>).map((e) => {item.decode('e')}).toList()"
            enc_item = item.encode("e")
            enc = "{v}" if enc_item == "e" else f"{{v}}.map((e) => {enc_item}).toList()"
            return DType(f"List<{item.dart}>", dec, enc)
        if t == "object" or (t is None and "additionalProperties" in s):
            ap = s.get("additionalProperties", True)
            if ap is True or ap == {}:
                return DType(
                    "Map<String, Object?>", "Map<String, Object?>.from({v} as Map)", "{v}"
                )
            val = self.dtype(ap, ctx + "{}")
            dec = (
                f"({{v}} as Map<String, dynamic>).map((k, e) => MapEntry(k, {val.decode('e')}))"
            )
            enc_val = val.encode("e")
            enc = "{v}" if enc_val == "e" else f"{{v}}.map((k, e) => MapEntry(k, {enc_val}))"
            return DType(f"Map<String, {val.dart}>", dec, enc)
        if not s or t is None:
            return DType("Object", "{v} as Object", "{v}", nullable=True)
        raise GenError(f"{ctx}: unsupported schema {s}")

    # --- models -----------------------------------------------------------------------------

    def gen_enum(self, name: str, s: Dict[str, Any]) -> str:
        values = s["enum"]
        if not all(isinstance(v, str) for v in values):
            raise GenError(f"{name}: only string enums are supported")
        out = doc_comment(s.get("description"), "")
        out += f"enum {name} {{\n"
        for v in values:
            out += f"  {camel(v)}({dstr(v)}),\n"
        out += (
            "\n  /// A value this app version does not know (the backend is newer).\n"
            "  unknown('');\n\n"
        )
        out += f"  const {name}(this.value);\n\n  final String value;\n\n"
        out += (
            f"  static {name} fromJson(String json) =>\n"
            f"      values.firstWhere((e) => e != unknown && e.value == json, orElse: () => unknown);\n\n"
        )
        out += (
            "  String toJson() {\n"
            f"    if (this == unknown) throw StateError('cannot send {name}.unknown');\n"
            "    return value;\n  }\n}\n"
        )
        return out

    def fields(self, name: str, s: Dict[str, Any]) -> List[Tuple[str, str, DType, bool, Any]]:
        """(json name, dart name, type, required-in-constructor, default literal)."""
        required = set(s.get("required", []))
        out = []
        for prop, ps in s.get("properties", {}).items():
            t = self.dtype(ps, f"{name}.{prop}")
            default = None
            if "default" in ps:
                default = self.default_literal(ps, t, f"{name}.{prop}")
            elif "const" in ps:
                default = dstr(ps["const"])
            if prop not in required and default is None and not t.nullable:
                t = t.as_nullable()
            is_req = prop in required and default is None
            out.append((prop, camel(prop), t, is_req, default))
        return out

    def default_literal(self, ps: Dict[str, Any], t: DType, ctx: str) -> Optional[str]:
        d = ps["default"]
        if d is None:
            return None
        if "$ref" in ps or "allOf" in ps:
            ref = ps.get("$ref") or ps["allOf"][0]["$ref"]
            enum = schema_ref_name(ref)
            if enum in self.enums:
                return f"{enum}.{camel(d)}"
        if isinstance(d, bool):
            return "true" if d else "false"
        if isinstance(d, (int, float)):
            return repr(float(d)) if t.name == "double" else repr(d)
        if isinstance(d, str):
            return dstr(d)
        if d == [] or d == {}:
            return "const []" if d == [] else "const {}"
        raise GenError(f"{ctx}: unsupported default {d!r}")

    def gen_model(self, name: str, s: Dict[str, Any]) -> str:
        if s.get("type") != "object":
            raise GenError(f"{name}: top-level schema must be an object or enum")
        fields = self.fields(name, s)
        has_optional = any(t.nullable and not req for _, _, t, req, _ in fields)
        out = doc_comment(s.get("description"), "")
        out += "@immutable\n"
        out += f"class {name} {{\n"
        # constructor
        if fields:
            out += f"  const {name}({{\n"
            for _, dn, t, req, default in fields:
                if req:
                    out += f"    required this.{dn},\n"
                elif default is not None:
                    out += f"    this.{dn} = {default},\n"
                else:
                    out += f"    this.{dn},\n"
            if has_optional:
                out += "    this.explicitNulls = const {},\n"
            out += "  });\n\n"
        else:
            out += f"  const {name}();\n\n"
        # fromJson
        out += f"  factory {name}.fromJson(Map<String, dynamic> json) => {name}(\n"
        for jn, dn, t, req, default in fields:
            if t.name == "MultipartFile":
                continue
            access = f"json[{dstr(jn)}]"
            if default is not None:
                out += f"        {dn}: {access} == null ? {default} : {t.decode(access)},\n"
            else:
                out += f"        {dn}: {t.decode(access)},\n"
        out += "      );\n\n"
        # fields
        for jn, dn, t, req, default in fields:
            ps = s["properties"][jn]
            out += doc_comment(ps.get("description"))
            out += f"  final {t.dart} {dn};\n\n"
        if has_optional:
            out += (
                "  /// JSON names of optional fields to send as an explicit `null` (PATCH: clear\n"
                "  /// the field). Other optional fields that are null are left out of [toJson].\n"
                "  final Set<String> explicitNulls;\n\n"
            )
        # toJson: null optional fields are omitted (PATCH semantics: absent = unchanged).
        out += "  Map<String, dynamic> toJson() => <String, dynamic>{\n"
        for jn, dn, t, req, default in fields:
            if t.name == "MultipartFile":
                continue
            if t.nullable and not req:
                inner = t.non_null().encode(f"{dn}!")
                out += (
                    f"        if ({dn} != null) {dstr(jn)}: {inner}\n"
                    f"        else if (explicitNulls.contains({dstr(jn)})) {dstr(jn)}: null,\n"
                )
            else:
                out += f"        {dstr(jn)}: {t.encode(dn)},\n"
        out += "      };\n\n"
        # toString for debugging (no values: tokens must never end up in logs)
        out += f"  @override\n  String toString() => '{name}(…)';\n"
        out += "}\n"
        return out

    def models_file(self) -> str:
        out = HEADER + "\n"
        body = ""
        for name in sorted(self.schemas):
            if name in SKIP_SCHEMAS or name in self.form_bodies:
                continue
            s = self.schemas[name]
            body += (self.gen_enum(name, s) if name in self.enums else self.gen_model(name, s))
            body += "\n"
        if "MultipartFile" in body:
            out += "import 'package:dio/dio.dart' show MultipartFile;\n"
        out += "import 'package:meta/meta.dart';\n\n"
        return out + body

    # --- operations -------------------------------------------------------------------------

    def operations(self) -> Dict[str, List[Tuple[str, str, Dict[str, Any]]]]:
        by_tag: Dict[str, List[Tuple[str, str, Dict[str, Any]]]] = {}
        for path, item in self.spec["paths"].items():
            for method, op in item.items():
                if method not in ("get", "post", "put", "patch", "delete"):
                    continue
                tags = op.get("tags") or ["default"]
                by_tag.setdefault(tags[0], []).append((path, method, op))
        return by_tag

    def success_response(self, op: Dict[str, Any]) -> Tuple[Optional[DType], str]:
        """(decoded type or None for no body, kind: json|none|sse)."""
        codes = sorted(c for c in op["responses"] if c.startswith("2"))
        if not codes:
            raise GenError(f"{op['operationId']}: no 2xx response")
        types = set()
        result: Tuple[Optional[DType], str] = (None, "none")
        for c in codes:
            content = op["responses"][c].get("content") or {}
            if not content:
                types.add("none")
                continue
            if "text/event-stream" in content:
                types.add("sse")
                result = (None, "sse")
                continue
            if "application/json" not in content:
                raise GenError(f"{op['operationId']}: unsupported response {list(content)}")
            t = self.dtype(content["application/json"]["schema"], op["operationId"])
            types.add(t.dart)
            result = (t, "json")
        if len(types) != 1:
            raise GenError(f"{op['operationId']}: 2xx responses differ: {types}")
        return result

    def gen_method(self, tag: str, path: str, method: str, op: Dict[str, Any]) -> str:
        op_id = op["operationId"]
        short = op_id[len(tag) + 1:] if op_id.startswith(tag + "_") else op_id
        mname = camel(short)
        params: List[str] = []  # Dart parameter declarations (named)
        path_expr = path
        query: List[Tuple[str, str, DType]] = []
        for p in op.get("parameters", []):
            t = self.dtype(p["schema"], f"{op_id}.{p['name']}")
            dn = camel(p["name"])
            if p["in"] == "path":
                if t.nullable:
                    raise GenError(f"{op_id}: nullable path parameter")
                params.append(f"required {t.dart} {dn}")
                val = t.encode(dn)
                path_expr = path_expr.replace(
                    "{" + p["name"] + "}", "${Uri.encodeComponent(" + (f"{val}.toString()" if t.name in ("int", "double", "bool") else val) + ")}"
                )
            elif p["in"] == "query":
                if p.get("required"):
                    params.append(f"required {t.dart} {dn}")
                else:
                    t = t.as_nullable()
                    params.append(f"{t.dart} {dn}")
                query.append((p["name"], dn, t))
            else:
                raise GenError(f"{op_id}: parameter in {p['in']} not supported")

        body_kind = None
        body_type: Optional[DType] = None
        if "requestBody" in op:
            content = op["requestBody"]["content"]
            if "application/json" in content:
                body_kind = "json"
                body_type = self.dtype(content["application/json"]["schema"], op_id + ".body")
                params.insert(0, f"required {body_type.dart} body")
            elif "multipart/form-data" in content:
                body_kind = "multipart"
                ref = schema_ref_name(content["multipart/form-data"]["schema"]["$ref"])
                for jn, dn, t, req, _ in self.fields(ref, self.schemas[ref]):
                    params.insert(0, f"{'required ' if req else ''}{t.dart} {dn}")
                body_type = DType(ref, "", "")
            else:
                raise GenError(f"{op_id}: unsupported request body {list(content)}")

        ret, kind = self.success_response(op)
        params.append("CancelToken? cancelToken")
        public = op.get("security") is None
        sig_ret = {
            "json": f"Future<{ret.dart if ret else 'void'}>",
            "none": "Future<void>",
            "sse": "Future<Response<ResponseBody>>",
        }[kind]

        out = doc_comment(op.get("summary"))
        if op.get("description"):
            out += "  ///\n" + doc_comment(op["description"])
        out += f"  ///\n  /// `{method.upper()} {path}` (`{op_id}`).\n"
        out += f"  {sig_ret} {mname}({{{', '.join(params)}}}) async {{\n"
        if query:
            out += "    final query = <String, dynamic>{\n"
            for jn, dn, t in query:
                enc = t.non_null().encode(dn)  # a parameter: promoted by the null check
                out += f"      if ({dn} != null) {dstr(jn)}: {enc},\n"
            out += "    };\n"
        data = "null"
        if body_kind == "json":
            data = body_type.encode("body")
        elif body_kind == "multipart":
            ref = body_type.name
            entries = []
            for jn, dn, t, req, _ in self.fields(ref, self.schemas[ref]):
                if t.name == "MultipartFile":
                    entries.append(f"MapEntry({dstr(jn)}, {dn})")
                else:
                    raise GenError(f"{op_id}: multipart field {jn} not supported")
            out += f"    final form = FormData()..files.addAll([{', '.join(entries)}]);\n"
            data = "form"
        opts = [f"method: {dstr(method.upper())}"]
        if public:
            opts.append("extra: const {kPublicEndpoint: true}")
        if kind == "sse":
            opts.append("responseType: ResponseType.stream")
            opts.append("headers: const {'Accept': 'text/event-stream'}")
        call_type = {"json": "Object?", "none": "void", "sse": "ResponseBody"}[kind]
        assign = "final response = " if kind != "none" else ""
        out += f"    {assign}await _dio.request<{call_type}>(\n"
        out += f"      '{path_expr}',\n"
        if data != "null":
            out += f"      data: {data},\n"
        if query:
            out += "      queryParameters: query,\n"
        out += f"      options: Options({', '.join(opts)}),\n"
        out += "      cancelToken: cancelToken,\n"
        out += "    );\n"
        if kind == "json" and ret is not None:
            out += f"    return {ret.decode('response.data')};\n"
        elif kind == "sse":
            out += "    return response;\n"
        out += "  }\n"
        return out

    def api_file(self) -> str:
        out = HEADER + "\n"
        out += "import 'package:dio/dio.dart';\n\n"
        out += "import 'models.dart';\n\n"
        out += (
            "/// `RequestOptions.extra` key set on endpoints that take no access token\n"
            "/// (login, refresh). The auth interceptor skips them.\n"
            "const kPublicEndpoint = 'kioku.public';\n\n"
        )
        by_tag = self.operations()
        classes = []
        for tag in sorted(by_tag):
            cname = camel(tag, upper=True) + "Api"
            classes.append((tag, cname))
            out += f"/// Endpoints tagged `{tag}`.\nclass {cname} {{\n"
            out += f"  const {cname}(this._dio);\n\n  final Dio _dio;\n\n"
            for path, method, op in sorted(by_tag[tag], key=lambda x: x[2]["operationId"]):
                out += self.gen_method(tag, path, method, op) + "\n"
            out += "}\n\n"
        out += "/// All endpoints, grouped by tag. Paths are relative to the dio `baseUrl`.\n"
        out += "class KiokuApi {\n  KiokuApi(Dio dio)\n      : "
        out += ",\n        ".join(f"{camel(tag)} = {cname}(dio)" for tag, cname in classes)
        out += ";\n\n"
        for tag, cname in classes:
            out += f"  final {cname} {camel(tag)};\n"
        out += "}\n"
        return out


def generate(spec_path: Path, out_dir: Path) -> None:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    gen = Generator(spec)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "models.dart").write_text(gen.models_file(), encoding="utf-8")
    (out_dir / "kioku_api.dart").write_text(gen.api_file(), encoding="utf-8")
    dart = shutil.which("dart")
    if dart is None:
        raise GenError("`dart` not found on PATH (needed to format the output)")
    subprocess.run([dart, "format", "--output=write", str(out_dir)], check=True,
                   stdout=subprocess.DEVNULL, cwd=APP_DIR)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--spec", type=Path, default=SPEC)
    ap.add_argument("--check", action="store_true", help="fail if the output is out of date")
    args = ap.parse_args()
    try:
        if not args.check:
            generate(args.spec, OUT_DIR)
            print(f"wrote {OUT_DIR.relative_to(APP_DIR)}")
            return 0
        with tempfile.TemporaryDirectory() as tmp:
            tmp_out = Path(tmp) / "generated"
            generate(args.spec, tmp_out)
            stale = [
                f.name for f in sorted(tmp_out.iterdir())
                if not (OUT_DIR / f.name).exists()
                or (OUT_DIR / f.name).read_bytes() != f.read_bytes()
            ]
            extra = [f.name for f in OUT_DIR.glob("*.dart") if not (tmp_out / f.name).exists()]
            if stale or extra:
                print(f"generated client is out of date: {stale + extra}; run `make app-client`",
                      file=sys.stderr)
                return 1
            print("generated client is up to date")
            return 0
    except GenError as exc:
        print(f"gen_client: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
