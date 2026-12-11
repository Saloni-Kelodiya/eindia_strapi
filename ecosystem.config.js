// pm2 config for the live server: keeps Strapi running 24x7 and restarts it after a crash or reboot.
// Strapi itself starts the Python AI writer (my-strapi/src/ai-writer-process.ts), so this is the only process.
//   pm2 start ecosystem.config.js      (first time)
//   pm2 restart eindia-strapi          (after pulling new code + npm run build)
//   pm2 logs eindia-strapi             (see Strapi + AI writer logs)
module.exports = {
  apps: [
    {
      name: 'eindia-strapi',
      cwd: __dirname,
      script: 'node_modules/@strapi/strapi/bin/strapi.js',
      args: 'start',
      env: { NODE_ENV: 'production' },
      autorestart: true,
      max_restarts: 50,
      restart_delay: 5000,
      kill_timeout: 15000, // time for Strapi to stop the Python writer cleanly
      max_memory_restart: '2G',
      time: true,
    },
  ],
};
