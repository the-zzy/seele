const { spawnSync } = require('child_process')
const path = require('path')
const fs = require('fs')
const crypto = require('crypto')

const cli = require.resolve('@vue/cli-service/bin/vue-cli-service.js')
const privatePathFile = path.resolve(__dirname, '../../deploy/private-path.txt')
if (!fs.existsSync(privatePathFile)) {
  fs.writeFileSync(privatePathFile, `/s/${crypto.randomBytes(16).toString('hex')}/\n`)
}
const privatePath = fs.readFileSync(privatePathFile, 'utf8').trim()
if (!/^\/s\/[a-f0-9]{32}\/$/.test(privatePath)) {
  throw new Error('Invalid deploy/private-path.txt')
}
for (const [mode, dest] of [['public', 'dist'], ['private', 'private-dist']]) {
  const result = spawnSync(process.execPath, [cli, 'build', '--dest', dest], {
    cwd: path.resolve(__dirname, '..'),
    env: { ...process.env, VUE_APP_SITE_MODE: mode, VUE_APP_PRIVATE_PATH: privatePath },
    stdio: 'inherit'
  })
  if (result.status !== 0) process.exit(result.status || 1)
}
