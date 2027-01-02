#!/usr/bin/env node
// Запускает программу bormo из пакета npm под эту систему (#237).
"use strict";

const { spawn } = require("node:child_process");
const path = require("node:path");

const SYSTEMS = ["darwin", "linux-x64", "linux-arm64", "win32-x64", "win32-arm64"];
const SITE = "https://mbutov.github.io/bormotograf/";
const IS_WINDOWS = process.platform === "win32";
const CANNOT_START = 1;

/** Returns the path to the native program of this system. */
function findProgram() {
    const isMac = process.platform === "darwin";
    const system = isMac ? "darwin" : `${process.platform}-${process.arch}`;
    if (!SYSTEMS.includes(system)) {
        throw new Error(`для ${system} готовой программы нет, другие способы установки: ${SITE}`);
    }
    const packageName = `@bormotograf/${system}`;
    try {
        const description = require.resolve(`${packageName}/package.json`);
        return path.join(path.dirname(description), IS_WINDOWS ? "bormo.exe" : "bormo");
    } catch {
        throw new Error(`нет пакета ${packageName}: переустановите bormotograf без --omit=optional`);
    }
}

/**
 * Returns the environment for the program.
 *
 * Windows does not stop a child together with its parent: the program watches this process itself.
 */
function environmentFor(program) {
    if (!IS_WINDOWS) {
        return process.env;
    }
    const { version } = require("../package.json");
    return { ...process.env, BORMO_ENTRY: JSON.stringify({ version, program, pid: process.pid }) };
}

/** Passes the signals on and ends the way the program has ended. */
function follow(running) {
    // Ctrl+C терминал посылает обоим процессам сам
    process.on("SIGINT", () => {});
    for (const signal of ["SIGTERM", "SIGHUP"]) {
        process.on(signal, () => running.kill(signal));
    }
    running.on("error", fail);
    running.on("exit", (code, signal) => {
        if (signal) {
            process.removeAllListeners(signal);
            process.kill(process.pid, signal);
        } else {
            process.exitCode = code;
        }
    });
}

function fail(error) {
    console.error(`bormo: ${error.message}`);
    process.exitCode = CANNOT_START;
}

try {
    const program = findProgram();
    follow(spawn(program, process.argv.slice(2), { stdio: "inherit", env: environmentFor(program) }));
} catch (error) {
    fail(error);
}
