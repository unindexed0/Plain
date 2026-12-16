//! OpenAPI documentation for an app's JSON replies. Mirrors plainc/api.py.

use serde_json::{json, Map, Value};

use crate::core::{stmt_exprs, walk, walk_expr, Ex, Spec, S};
use crate::parser::Kinds;
use std::collections::HashSet;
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

fn owned(paths: &mut Map<String,Value>, address: &str, edit: &str, workspace:bool) {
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
        json!({"responses":responses,"x-plain-access":if workspace {"workspace-record-owner"} else {"record-owner"}})
    };
    let key = json!({"name":"id","in":"path","required":true,"schema":{"type":"string"}});
    let token = json!({"name":"X-Plain-CSRF","in":"header","required":true,"schema":{"type":"string"}});
    let mut view = operation("Your record.",obj.clone(), &["403","404"]);
    view["parameters"]=json!([key.clone()]);
    let mut change=operation("The updated record.",obj.clone(), &["400","403","404","413","415"]);
    change["parameters"]=json!([key,token]);
    let db_error = "The configured workspace database is unavailable.";
    if workspace {
        view["responses"]["503"] = response(db_error,err.clone());
        change["responses"]["503"] = response(db_error,err.clone());
        change["parameters"].as_array_mut().unwrap().push(json!({"name":"X-Plain-Workspace","in":"header","required":true,"schema":{"type":"string"}}));
        change["responses"]["409"] = response("Workspace changed.",err.clone());
    }
    change["requestBody"]=json!({"required":true,"content":{"application/json":{"schema":{"type":"object",
        "properties":{(edit):{"type":"string"}},"required":[edit],"additionalProperties":false}}}});
    let mut list = operation("Your records.",json!({"type":"array","items":obj}), &["403"]);
    if workspace { list["responses"]["503"] = response(db_error,err.clone()); }
    paths.insert(address.into(),json!({"get":list}));
    paths.insert(format!("{address}/{{id}}"),json!({"get":view,"patch":change}));
    if workspace {
        let access="authenticated workspace membership";
        let state=json!({"type":"object","properties":{"active":{"type":"string"},"epoch":{"type":"string"},"role":{"type":"string"}}});
        let form=json!({"required":true,"content":{"application/x-www-form-urlencoded":{"schema":{"type":"object",
            "properties":{"value":{"type":"string"},"proof":{"type":"string","format":"password"},"_csrf":{"type":"string"}},
            "required":["value","proof","_csrf"]}}}});
        paths.insert("/workspace".into(),json!({
            "get":{"x-plain-access":access,"responses":{"200":response("The active workspace.",state.clone()),"403":response("Forbidden.",err.clone())}},
            "post":{"x-plain-access":access,"requestBody":form,"responses":{"200":response("The selected workspace.",state),
                "400":response("Invalid workspace form.",err.clone()),"403":response("Forbidden.",err.clone()),
                "415":response("Expected form data.",err.clone())}}}));
        paths.insert("/workspace/events/{epoch}".into(),json!({"get":{"x-plain-access":access,
            "parameters":[{"name":"epoch","in":"path","required":true,"schema":{"type":"string"}}],
            "responses":{"200":{"description":"Current workspace change notification.",
                      "content":{"text/event-stream":{"schema":{"type":"string"}}}},
                      "403":response("Forbidden.",err.clone()),"409":response("Workspace changed.",err.clone()),
                      "503":response(db_error,err)}}}));
    }
}

pub fn request_contract(kinds:&Kinds,path:&str,p_kind:&str,q_kind:&str,b_kind:&str) -> Result<String,&'static str>{
    fn name(s:&str)->bool{
        let mut b=s.bytes();
        b.next().is_some_and(|c| c.is_ascii_alphabetic()||c==b'_')&&
            b.all(|c|c.is_ascii_alphanumeric()||c==b'_')
    }
    let invalid_path="A checked API path uses /api/ and literal parts or whole {field} parts.";
    let mut placeholders=HashSet::new();
    let mut repeated=false;
    for part in path.strip_prefix("/api/").ok_or(invalid_path)?.split('/') {
        if let Some(field)=part.strip_prefix('{').and_then(|s|s.strip_suffix('}')).filter(|s|name(s)){
            repeated|=!placeholders.insert(field);
        }else if part.is_empty()||!part.bytes().all(|c|c.is_ascii_alphanumeric()||matches!(c,b'-'|b'_')){
            return Err(invalid_path);
        }
    }
    let mut values=Vec::new();
    let mut wire=HashSet::new();
    let mut at_path=HashSet::new();
    for (location,k) in [("path",p_kind),("query",q_kind),("body",b_kind)]{
        if k.is_empty()&&location!="body"{continue;}
        let kind=kinds.by_name.get(k).filter(|k|k.parent.is_empty()&&k.members.is_empty()&&!k.fields.is_empty())
            .ok_or("A checked request needs a plain, nonempty kind for each declared part.")?;
        for key in &kind.fields{
            let field=kind.field_display[key].replace(' ',"_");
            let specs=kind.field_specs.borrow();
            let invalid="Checked fields need identifier names and an explicit number, text or yes/no type.";
            if !name(&field){return Err(invalid);}
            let typ=match specs.get(key){Some(Spec::Int)=>"integer",Some(Spec::Text)=>"string",Some(Spec::Bool)=>"boolean",_=>return Err(invalid)};
            if location!="body"&&!wire.insert(field.clone()){return Err("Checked path and query fields must have distinct names.");}
            if location=="path"{at_path.insert(field.clone());}
            values.push((location,field,typ));
        }
    }
    if repeated||!at_path.iter().map(String::as_str).collect::<HashSet<_>>().eq(&placeholders){
        return Err("The checked path kind must name each path placeholder exactly once.");
    }
    if values.len()>128{return Err("A checked request can have at most 128 fields.");}
    Ok(serde_json::to_string(&values).expect("static request contract"))
}

fn typed_operation(access:&str,encoded:&str)->Value{
    let mut parameters=vec![json!({"name":"X-Plain-CSRF","in":"header","required":true,"schema":{"type":"string"}})];
    let mut properties=Map::new();
    for (loc,field,kind) in serde_json::from_str::<Vec<(String,String,String)>>(encoded).expect("static request contract"){
        let mut schema=json!({"type":kind});
        if kind=="integer"{
            schema["format"]=json!("int64");
            schema["minimum"]=json!(-999999999999999999_i64);
            schema["maximum"]=json!(999999999999999999_i64);
            schema["x-plain-integer-token"]=json!(true);
        }
        if loc=="body"{properties.insert(field,schema);}
        else{parameters.push(json!({"name":field,"in":loc,"required":true,"schema":schema}));}
    }
    let required:Vec<_>=properties.keys().collect();
    let err=json!({"type":"object","properties":{"error":{"type":"string"},
        "in":{"type":"string","enum":["path","query","body"]},"field":{"type":"string"}},"required":["error"]});
    let problem=|description:&str|response(description,err.clone());
    json!({"responses":{"default":{"description":"The authored handler's response."},
        "400":problem("Invalid request input."),"403":problem("Forbidden."),
        "413":problem("The JSON object is too large."),"415":problem("Expected application/json.")},
        "x-plain-access":access,"parameters":parameters,
        "requestBody":{"required":true,"content":{"application/json":{"schema":
            {"type":"object","properties":properties,"required":required,"additionalProperties":false}}}}})
}

pub fn api_schemas(prog: &[S], types: &Types) -> Res<(String, std::collections::BTreeMap<String, String>)> {
    let mut versions = std::collections::BTreeMap::new();
    for st in walk(prog) {
        for expr in stmt_exprs(&st) {
            let mut all = Vec::new();
            walk_expr(&expr, &mut all);
            for e in all {
                if let Ex::Builtin(name, args) = &e.k {
                    if name == "api_schema" {
                        if let Some(arg) = args.first() {
                            let Ex::Text(version) = &arg.k else { unreachable!() };
                            if !versions.contains_key(version) {
                                versions.insert(version.clone(), openapi(prog, types, Some(version))?);
                            }
                        }
                    }
                }
            }
        }
    }
    Ok((openapi(prog, types, None)?, versions))
}

fn openapi(prog: &[S], types: &Types, version: Option<&str>) -> Res<String> {
    let prefix = format!("/api/{}", version.unwrap_or(""));
    let child = format!("{prefix}/");
    let included = |path: &str| version.is_none() || path == prefix || path.starts_with(&child);
    let mut components = Map::new();
    let mut paths = Map::new();
    let mut checked = Map::new();
    for st in walk(prog) {
        for expr in stmt_exprs(&st) {
            let mut all = Vec::new();
            walk_expr(&expr, &mut all);
            for e in all {
                let Ex::Builtin(name, args) = &e.k else { continue };
                if matches!(name.as_str(),"api_owned"|"api_workspace") {
                    let (Ex::Text(path),Ex::Text(edit)) = (&args[0].k,&args[1].k) else { unreachable!() };
                    if included(path) && !paths.contains_key(path) { owned(&mut paths,path,edit,name=="api_workspace"); }
                    continue;
                }
                if name=="api_typed" {
                    let (Ex::Text(encoded),Ex::Text(path),Ex::Text(access))=(&args[0].k,&args[1].k,&args[2].k) else {unreachable!()};
                    checked.insert(path.clone(),typed_operation(access,encoded));
                    continue;
                }
                if name=="api_resource" {
                    let (Ex::Text(path),Ex::Text(access)) = (&args[0].k,&args[1].k) else { unreachable!() };
                    if included(path) && !paths.contains_key(path) { paths.insert(path.clone(),resource(access)); }
                    continue;
                }
                if name != "api_data" {
                    continue;
                }
                let Ex::Text(path) = &args[1].k else { unreachable!() };
                if !included(path) { continue; }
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
    for (path,op) in checked { paths.entry(path).or_insert_with(||json!({}))["post"]=op; }
    if version.is_some() { paths.retain(|path, _| included(path)); }
    Ok(json!({"openapi": "3.1.0", "info": {"title": "Plain app API", "version": version.unwrap_or("1")},
              "paths": paths, "components": {"schemas": components}}).to_string())
}
