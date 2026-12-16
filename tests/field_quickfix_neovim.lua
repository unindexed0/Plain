local function run()
  local buf = vim.api.nvim_get_current_buf()
  local client = assert(vim.lsp.start({name="plain", cmd=vim.json.decode(vim.env.PLAIN_TEST_LSP),
    root_dir=vim.fs.dirname(vim.api.nvim_buf_get_name(buf))}))
  client = assert(vim.lsp.get_client_by_id(client))
  local row = 'say "' .. vim.fn.nr2char(0x1f600) .. '". say the wieght of box.'
  local fixed = 'say "' .. vim.fn.nr2char(0x1f600) .. '". say the weight of box.'
  local function change(text)
    vim.api.nvim_buf_set_lines(buf,2,3,false,{text})
  end
  local function current()
    return vim.api.nvim_buf_get_lines(buf,2,3,false)[1]
  end
  local function wait(predicate, message)
    assert(vim.wait(5000,predicate),message)
  end
  wait(function() return client.initialized and #vim.diagnostic.get(buf)==1 end,"initial field diagnostic")
  -- Bump the initial version so the built-in 0.10 WorkspaceEdit guard is exercised.
  change(row .. " ")
  wait(function() return (vim.lsp.util.buf_versions[buf] or 0) > 0 end,"positive document version")
  local function actions()
    local reply=assert(client.request_sync("textDocument/codeAction",{
      textDocument=vim.lsp.util.make_text_document_params(buf),
      range={start={line=2,character=0},["end"]={line=2,character=40}},
      context={diagnostics={},only={"quickfix"}}
    },5000,buf))
    assert(not reply.err,vim.inspect(reply))
    return reply.result
  end
  local outdated=assert(actions()[1])
  local edit=outdated.edit.documentChanges[1]
  assert(edit.edits[1].range.start.character==18,vim.inspect(edit))
  assert(edit.edits[1].range["end"].character==24,vim.inspect(edit))
  assert(edit.edits[1].newText=="weight")
  assert(outdated.title=='Replace field "wieght" with "weight"')
  assert(current()==row.." ","fetching the preview must not edit")
  change(row)
  wait(function() return vim.lsp.util.buf_versions[buf]>edit.textDocument.version end,"document advanced")
  vim.lsp.util.apply_workspace_edit(outdated.edit,client.offset_encoding)
  assert(current()==row,"Neovim applied an outdated versioned edit")

  -- Simulate a user's explicit selection in the actual editor's code-action UI.
  local selected=false
  vim.ui.select=function(items,opts,callback)
    assert(current()==row,"editor changed text before selection")
    assert(#items==1,vim.inspect(items))
    assert(opts.format_item(items[1]):find('Replace field "wieght" with "weight"',1,true))
    selected=true
    callback(items[1],1)
  end
  vim.api.nvim_win_set_cursor(0,{3,22})
  vim.lsp.buf.code_action({context={only={"quickfix"}},apply=false})
  wait(function() return selected and current()==fixed end,"selected edit not applied")
  wait(function() return #vim.diagnostic.get(buf)==0 end,"recheck did not clear diagnostic")
  print("field preview UTF-16 18:24; stale edit refused; selected field repair applied; recheck clear")
end
local ok, err=xpcall(run,debug.traceback)
if not ok then io.stderr:write(err.."\n");vim.cmd("cquit") else vim.cmd("qall!") end
