import net from "node:net";

const MIN_PORT = 1;
const MAX_PORT = 65535;
const LOOPBACK_HOST = "127.0.0.1";

const probeLoopbackPort = (port: number): Promise<boolean> =>
  new Promise((resolve) => {
    const server = net.createServer();
    server.unref();
    server.once("error", () => {
      resolve(false);
    });
    server.once("listening", () => {
      server.close(() => resolve(true));
    });
    server.listen(port, LOOPBACK_HOST);
  });

export const findFreeLoopbackPort = async (
  preferred = 18980,
  maxAttempts = 50,
): Promise<number> => {
  if (!Number.isInteger(preferred) || preferred < MIN_PORT || preferred > MAX_PORT) {
    throw new RangeError(`Preferred port must be an integer between ${MIN_PORT} and ${MAX_PORT}.`);
  }
  if (!Number.isInteger(maxAttempts) || maxAttempts < 1) {
    throw new RangeError("maxAttempts must be a positive integer.");
  }

  for (let offset = 0; offset < maxAttempts; offset += 1) {
    const candidate = preferred + offset;
    if (candidate > MAX_PORT) {
      break;
    }
    if (await probeLoopbackPort(candidate)) {
      return candidate;
    }
  }
  throw new Error(
    `No free loopback port found in range ${preferred}-${Math.min(preferred + maxAttempts - 1, MAX_PORT)}.`,
  );
};
