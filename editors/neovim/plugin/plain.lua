if vim.g.loaded_plain_neovim or vim.fn.has("nvim-0.10") == 0 then
  return
end
vim.g.loaded_plain_neovim = true

vim.filetype.add({ extension = { eng = "plain" } })
local group = vim.api.nvim_create_augroup("PlainEditor", { clear = true })
vim.api.nvim_create_autocmd("FileType", {
  group = group,
  pattern = "plain",
  callback = function(event)
    local buffer = event.buf
    local name = vim.api.nvim_buf_get_name(buffer)
    if name == "" or vim.bo[buffer].buftype ~= "" or name:match("^%a[%w+.-]*://") then
      return
    end
    local executable = vim.g.plain_lsp_executable or vim.fn.exepath("plain")
    if type(executable) ~= "string" or executable == "" or vim.fn.executable(executable) ~= 1 then
      vim.notify_once("Plain: install plain on PATH or set vim.g.plain_lsp_executable.", vim.log.levels.WARN)
      return
    end
    vim.lsp.start({
      name = "plain",
      cmd = { executable, "lsp" },
      root_dir = vim.fs.root(buffer, { "plain.lock", ".git" }) or vim.fs.dirname(name),
    }, { bufnr = buffer })
  end,
})
