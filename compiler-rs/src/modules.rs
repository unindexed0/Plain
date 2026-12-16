//! Opt-in, file-local prefix function bindings. Mirrors plainc/modules.py.
use std::rc::Rc;
use indexmap::IndexMap;
use crate::core::{Pat, Sig};
use indexmap::IndexSet;
use crate::parser::abspath;
use crate::syntax::{EngError, Res, Sentence, Tok};

pub enum Directive {
    Declare(String, bool),
    Only(String, String),
    Template(String, String),
}

pub fn directive(t: &[Tok]) -> Option<Directive> {
    if t.first()?.kind != "USE" {
        return None;
    }
    if t.len() == 5 && t[1].is_word(&["template"]) && t[2].kind == "STR"
        && t[3].is_word(&["for"]) && t[4].kind == "STR" {
        return Some(Directive::Template(t[2].value.clone(), t[4].value.clone()));
    }
    if t.len() == 3 && t[1].is_word(&["export", "private"]) && t[2].kind == "WORD" {
        return Some(Directive::Declare(t[2].value.clone(), t[1].value == "export"));
    }
    if matches!(t.len(), 4 | 6) && t[1].kind == "STR" && t[2].is_word(&["only"])
        && t[2..].iter().all(|x| x.kind == "WORD") && (t.len() == 4 || t[4].is_word(&["as"])) {
        return Some(Directive::Only(t[3].value.clone(), t[t.len()-1].value.clone()));
    }
    None
}

type Names = IndexMap<String, Sig>;

#[derive(Clone)]
pub struct Template {
    pub pattern: Vec<Pat>,
    pub target: Sig,
    pub address: String,
    pub line: u32,
}

#[derive(Default)]
pub struct Modules {
    pub cache_sources: Vec<String>,
    pub(crate) navigation_docs: Option<std::rc::Rc<IndexMap<String, String>>>,
    pub(crate) navigation_sources: Option<IndexMap<String, String>>,
    pub(crate) recipe_sources: Option<IndexMap<String, String>>,
    pub named_entries: IndexSet<String>,
    pub declarations: IndexMap<String, IndexMap<String, (bool, u32)>>,
    pub edges: Vec<(Sentence, String, Option<Directive>)>,
    pub bindings: IndexMap<String, Names>,
    pub package_users: IndexMap<String, IndexSet<String>>,
    pub template_headers: Vec<(String, Sentence, String, String)>,
    pub templates: IndexMap<String, IndexMap<String, Vec<Template>>>,
}

impl Modules {
    pub fn declare(&mut self, s: &Sentence, name: String, public: bool) -> Res<()> {
        let entries = self.declarations.entry(s.file.clone()).or_default();
        if entries.contains_key(&name) {
            return Err(EngError::new(format!("Duplicate visibility for \"{}\".", name), s.line, &s.file));
        }
        entries.insert(name, (public, s.line));
        Ok(())
    }

    pub fn bind(&mut self, sigs: &[Sig]) -> Res<()> {
        if self.declarations.is_empty() && self.edges.iter().all(|(_, _, d)| d.is_none()) {
            return Ok(());
        }
        for sig in sigs {
            if !self.declarations.contains_key(&sig.file) {
                continue;
            }
            let name = match &sig.pattern[0] {
                Pat::Lit { kind, value } if kind == "WORD" && !sig.adjective && (sig.returns || (self.named_entries.contains(&sig.file)
                    && !sig.part && sig.dispatch.is_none() && sig.member_of.borrow().is_empty())) => value,
                _ => return Err(EngError::new("Explicit modules support only prefix functions.", sig.line, &sig.file)),
            };
            let local = self.bindings.entry(sig.file.clone()).or_default();
            if local.insert(name.clone(), sig.clone()).is_some() {
                return Err(EngError::new(format!("Module function \"{}\" needs a unique first word.", name), sig.line, &sig.file));
            }
        }
        let mut exported = IndexMap::new();
        for (file, entries) in &self.declarations {
            let mut public = Names::new();
            for (name, (visible, line)) in entries {
                let sig = self.bindings.get(file).and_then(|m| m.get(name)).ok_or_else(||
                    EngError::new(format!("No function starts with \"{}\" in this file.", name), *line, file))?;
                if *visible {
                    public.insert(name.clone(), sig.clone());
                }
            }
            exported.insert(abspath(file), public);
        }
        for (s, target, form) in &self.edges {
            let public = exported.get(target);
            let selected = if let Some(Directive::Only(name, alias)) = form {
                let sig = public.and_then(|m| m.get(name)).ok_or_else(||
                    EngError::new(format!("This file does not export \"{}\".", name), s.line, &s.file))?;
                vec![(alias, sig)]
            } else {
                public.into_iter().flatten().collect()
            };
            for (alias, sig) in selected {
                let names = self.bindings.entry(s.file.clone()).or_default();
                if names.get(alias).is_some_and(|other| !Rc::ptr_eq(other, sig)) {
                    return Err(EngError::new(format!("More than one function is bound to \"{}\".", alias), s.line, &s.file));
                }
                names.insert(alias.clone(), sig.clone());
            }
        }
        Ok(())
    }
}
