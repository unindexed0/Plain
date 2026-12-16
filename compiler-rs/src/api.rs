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

fn resource(access: &str) -> Value {
    let obj = json!({"type": "object", "additionalProperties": true});
    let err = json!({"type": "object", "properties": {"error": {"type": "string"}}, "required": ["error"]});
    let mut ops = Map::new();
    let get_errors: &[&str] = if access=="session" { &["404"] } else { &["403", "404"] };
    for (method, code, errors) in [
        ("get", "200", get_errors),
        ("post", "201", &["400", "403", "409", "413", "415"]),
        ("put", "200", &["400", "403", "404", "413", "415"]),
        ("patch", "200", &["400", "403", "404", "413", "415"]),
        ("delete", "204", &["403", "404"]),
    ] {
        let mut good = if code == "204" { json!({"description": "Deleted."}) }
            else { response(if code == "201" { "Created." } else { "The resource." }, obj.clone()) };
        if code == "201" { good["headers"] = json!({"Location": {"schema": {"type": "string"}}}); }
        let mut responses = Map::new();
        responses.insert(code.to_owned(), good);
        for &e in errors {
            let desc = match e {
                "400" => "Invalid JSON object.", "403" => "Forbidden.", "404" => "The resource is missing.",
                "409" => "The resource already exists.", "413" => "The JSON object is too large.",
                _ => "Expected application/json.",
            };
            responses.insert(e.to_owned(), response(desc, err.clone()));
        }
        let mut op = json!({"responses": responses, "x-plain-access": access});
        if method != "get" {
            op["parameters"] = json!([{"name": "X-Plain-CSRF", "in": "header", "required": true, "schema": {"type": "string"}}]);
        }
        if matches!(method, "post" | "put" | "patch") {
            op["requestBody"] = json!({"required": true, "content": {"application/json": {"schema": obj}}});
        }
        ops.insert(method.to_owned(), op);
    }
    Value::Object(ops)
}

fn owned(paths: &mut Map<String,Value>, address: &str, edit: &str) {
    let obj = json!({"type":"object","additionalProperties":{"type":"string"}});
    let err = json!({"type":"object","properties":{"error":{"type":"string"}},"required":["error"]});
    let operation = |description: &str, shape: Value, codes: &[&str]| {
        let mut responses = Map::new();
        responses.insert("200".into(),response(description,shape));
        for &c in codes {
            let text = match c {"400"=>"Only the editable text field may be written.","403"=>"Forbidden.",
                "404"=>"Record not found.","413"=>"JSON object too large.",_=>"Expected application/json."};
            responses.insert(c.into(),response(text,err.clone()));
        }
        json!({"responses":responses,"x-plain-access":"record-owner"})
    };
    let key = json!({"name":"id","in":"path","required":true,"schema":{"type":"string"}});
    let token = json!({"name":"X-Plain-CSRF","in":"header","required":true,"schema":{"type":"string"}});
    let mut view = operation("Your record.",obj.clone(), &["403","404"]);
    view["parameters"]=json!([key.clone()]);
    let mut change=operation("The updated record.",obj.clone(), &["400","403","404","413","415"]);
    change["parameters"]=json!([key,token]);
    change["requestBody"]=json!({"required":true,"content":{"application/json":{"schema":{"type":"object",
        "properties":{(edit):{"type":"string"}},"required":[edit],"additionalProperties":false}}}});
    paths.insert(address.into(),json!({"get":operation("Your records.",json!({"type":"array","items":obj}), &["403"])}));
    paths.insert(format!("{address}/{{id}}"),json!({"get":view,"patch":change}));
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
                if name=="api_owned" {
                    let (Ex::Text(path),Ex::Text(edit)) = (&args[0].k,&args[1].k) else { unreachable!() };
                    if !paths.contains_key(path) { owned(&mut paths,path,edit); }
                    continue;
                }
                if name=="api_resource" {
                    let (Ex::Text(path),Ex::Text(access)) = (&args[0].k,&args[1].k) else { unreachable!() };
                    if !paths.contains_key(path) { paths.insert(path.clone(),resource(access)); }
                    continue;
                }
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
