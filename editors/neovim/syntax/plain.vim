" Lightweight highlighting only; plain lsp, not these patterns, parses programs.
if exists("b:current_syntax")
  finish
endif

syntax case ignore
syntax match plainStatement /^\s*\zs\%(set\|say\|show\|use\|to\|write\|read\|give\)\>/
syntax match plainControl /^\s*\zs\%(if\|otherwise\|while\|until\|repeat\|for each\|try\|when\)\>/
syntax match plainNumber /\<\d\+\%([.]\d\+\)\?\>/
syntax region plainString start=/"/ skip=/\\[\\"]/ end=/"/ oneline
syntax match plainComment /^\s*\%(#\|note:\).*$/
highlight default link plainStatement Statement
highlight default link plainControl Conditional
highlight default link plainNumber Number
highlight default link plainString String
highlight default link plainComment Comment
let b:current_syntax = "plain"
