-- Execute through the actual Neovim process; nil/partial/stale results are errors.
local function run()
  local buffer = vim.api.nvim_get_current_buf()
  assert(vim.bo[buffer].filetype == "plain", "the .eng file was not detected")
  assert(vim.bo[buffer].commentstring == "# %s")
  assert(vim.fn.synIDattr(vim.fn.synID(1, 1, 1), "name") == "plainComment")
  assert(vim.fn.synIDattr(vim.fn.synID(3, 1, 1), "name") == "plainStatement")
  assert(vim.fn.synIDattr(vim.fn.synID(3, 48, 1), "name") == "plainString")
  local client
  assert(vim.wait(5000, function()
    local list = vim.lsp.get_clients({ bufnr = buffer, name = "plain" })
    assert(#list <= 1, "duplicate language server")
    client = list[1]
    return client and client.initialized
  end), "plain lsp did not initialize")
  assert(client.config.cmd[2] == "lsp")
  assert(vim.bo[buffer].omnifunc == "v:lua.vim.lsp.omnifunc", "Neovim's LSP completion entry is not active")
  assert(client.config.root_dir == vim.fs.dirname(vim.api.nvim_buf_get_name(buffer)), vim.inspect({client.config.root_dir, vim.api.nvim_buf_get_name(buffer)}))

  local function params(line, column)
    return {
      textDocument = vim.lsp.util.make_text_document_params(buffer),
      position = { line = line, character = column },
    }
  end

  -- Exercise the actual hover UI API and read its generated floating buffer.
  vim.api.nvim_win_set_cursor(0, { 5, 1 })
  vim.lsp.buf.hover()
  local hovered
  assert(vim.wait(5000, function()
    for _, win in ipairs(vim.api.nvim_list_wins()) do
      local config = vim.api.nvim_win_get_config(win)
      if config.relative ~= "" then
        local lines = vim.api.nvim_buf_get_lines(vim.api.nvim_win_get_buf(win), 0, -1, false)
        local text = table.concat(lines, "\n")
        if text:find("Read as:", 1, true) and text:find("contact name", 1, true) then
          hovered = text
          vim.api.nvim_win_close(win, true)
          return true
        end
      end
    end
  end), "plain hover did not appear")

  local function line(value)
    vim.api.nvim_buf_set_lines(buffer, 3, 4, false, { value })
  end
  local function diagnostic(message)
    assert(vim.wait(5000, function()
      local entries = vim.diagnostic.get(buffer)
      if message == nil then
        return #entries == 0
      else
        return #entries == 1 and entries[1].lnum == 3 and entries[1].source == "plain"
          and entries[1].message == message
      end
    end), "diagnostics did not refresh; got " .. vim.inspect(vim.diagnostic.get(buffer)))
  end
  local prefix, suffix = "set the contact n", ' of delivery to "new".'
  line(prefix .. suffix)
  local message = "Write it like: set age to 18."
  diagnostic(message)
  local reply = assert(client.request_sync("textDocument/completion", params(3, #prefix), 5000, buffer))
  assert(not reply.err, vim.inspect(reply))
  local items = reply.result.items or reply.result
  assert(#items == 1 and items[1].label == "contact name", vim.inspect(items))
  local edit = items[1].textEdit
  assert(edit.newText == "contact name" and edit.range.start.character == 8
    and edit.range["end"].character == #prefix)
  vim.lsp.util.apply_text_edits({ edit }, buffer, client.offset_encoding)
  assert(vim.api.nvim_buf_get_lines(buffer, 3, 4, false)[1] == "set the contact name" .. suffix)
  diagnostic(nil)
  vim.cmd("hide edit control.txt")
  local control = vim.api.nvim_get_current_buf()
  assert(vim.bo[control].filetype ~= "plain")
  assert(#vim.lsp.get_clients({ bufnr = control, name = "plain" }) == 0)
  print(vim.json.encode({
    filetype = "plain", syntax = "comments/statements/strings",
    hover = hovered, completion = items[1].label, diagnosis = message, cleared = true, txt_unattached = true,
  }))
end

local ok, err = xpcall(run, debug.traceback)
if not ok then
  io.stderr:write(err .. "\n")
  vim.cmd("cquit")
else
  vim.cmd("qall!")
end
