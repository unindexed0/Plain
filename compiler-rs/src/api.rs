//! OpenAPI documentation for an app's JSON replies. Mirrors plainc/api.py.

use serde_json::{json, Map, Value};

use crate::core::{stmt_exprs, walk, walk_expr, Ex, S};
use crate::syntax::{EngError, Res};
use crate::types::{Ty, Types};

fn schema(t: &Ty, types: &Types, components: &mut Map<String, Value>) -> Value {
    let name = t.name();
    if let Some(kind) = name.strip_prefix("Kind:") {
        if !components.contains_key(kind) {
            components.insert(kind.into(), Value::Null);
            let info = &types.kinds()[kind];
            let properties: Map<String, Value> = types.kind_fields(info).iter().map(|(field, t)| {
                (info.field_display[field].replace(' ', "_"), schema(t, types, components))
            }).collect();
            let required: Vec<_> = properties.keys().collect();
            let object = json!({"type": "object", "properties": properties, "required": required});
            components.insert(kind.into(), object);
        }
        return json!({"anyOf": [{"$ref": format!("#/components/schemas/{}", kind)}, {"type": "null"}]});
    }
    match name {
        "List" => json!({"type": "array", "items": schema(t.arg(0), types, components)}),
        "Map" => json!({"type": "object", "additionalProperties": schema(t.arg(1), types, components)}),
        "Maybe" => json!({"anyOf": [schema(t.arg(0), types, components), {"type": "null"}]}),
        "Int" => json!({"type": "integer"}),
        "Text" => json!({"type": "string"}),
        "Bool" => json!({"type": "boolean"}),
        "Float" | "Ratio" => json!({"type": "number"}),
        n if n.starts_with("Money:") => json!({"type": "number"}),
        _ => json!({"type": "null"}),
    }
}

fn response(description: &str, content: Value) -> Value {
    json!({"description": description, "content": {"application/json": {"schema": content}}})
}

pub fn openapi(prog: &[S], types: &Types) -> Res<String> {
    let mut components = Map::new();
    let mut paths = Map::new();
    for st in walk(prog) {
        for expr in stmt_exprs(&st) {
            let mut all = Vec::new();
            walk_expr(&expr, &mut all);
            for e in all {
                let Ex::Builtin(name, args) = &e.k else { continue };
                if name != "api_data" {
                    continue;
                }
                let Ex::Text(path) = &args[1].k else { unreachable!() };
                let value_type = types.of(&args[0]);
                let mut t = &value_type;
                while t.name() == "Maybe" {
                    t = t.arg(0);
                }
                if matches!(t.name(), "Function" | "Job" | "Nothing") {
                    return Err(EngError::new("An app API answers with data, like text, a list or a thing.", st.line, &st.file));
                }
                let kind = t.name().starts_with("Kind:");
                let mut success = schema(t, types, &mut components);
                if kind {
                    success = success["anyOf"][0].take();
                }
                let mut responses = Map::new();
                responses.insert("200".into(), response("The app's data.", success));
                if kind || value_type.name() == "Maybe" {
                    responses.insert("404".into(), response("The value is missing.", json!({"type": "object",
                        "properties": {"error": {"type": "string"}}, "required": ["error"]})));
                }
                paths.insert(path.clone(), json!({"get": {"responses": responses}}));
            }
        }
    }
    Ok(json!({"openapi": "3.1.0", "info": {"title": "Plain app API", "version": "1"},
              "paths": paths, "components": {"schemas": components}}).to_string())
}
