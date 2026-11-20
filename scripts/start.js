const path = require('node:path');
const { concurrently } = require('concurrently');

const projectRoot = path.resolve(__dirname, '..');
const backendDirectory = path.join(projectRoot, 'backend');
const frontendDirectory = path.join(projectRoot, 'frontend');
const python = process.platform === 'win32'
  ? path.join(backendDirectory, '.venv', 'Scripts', 'python.exe')
  : path.join(backendDirectory, '.venv', 'bin', 'python');
let interrupted = false;
process.on('SIGINT', () => { interrupted = true; });

const { result } = concurrently([
  {
    command: `"${python}" -m uvicorn main:app --reload --port 8000`,
    name: 'Backend',
    cwd: backendDirectory,
  },
  {
    command: `node "${path.join(projectRoot, 'scripts', 'frontend-dev-server.js')}"`,
    name: 'Frontend',
    cwd: frontendDirectory,
  },
], {
  prefix: '{name}',
  prefixColors: ['blue', 'magenta'],
  killOthersOn: ['failure', 'success'],
  killTimeout: 5000,
});

result.then(events => {
  if (interrupted) return;
  const exited = events.map(event => {
    const command = event.command;
    const status = event.exitCode === null ? `signal ${event.signal || 'unknown'}` : `exit code ${event.exitCode}`;
    return `${command.name}: ${status}`;
  });
  console.error(`Startup stopped because a service exited: ${exited.join('; ')}`);
  process.exitCode = 1;
}).catch(error => {
  if (interrupted) return;
  if (error && error.length) {
    const exited = error.map(event => {
      const status = event.exitCode === null ? `signal ${event.signal || 'unknown'}` : `exit code ${event.exitCode}`;
      return `${event.command.name}: ${status}`;
    });
    console.error(`A service failed; the other service was stopped: ${exited.join('; ')}`);
  } else {
    console.error('Unable to start the development services:', error);
  }
  process.exitCode = 1;
});
