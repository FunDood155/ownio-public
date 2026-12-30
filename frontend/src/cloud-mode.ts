import { tailnetOrigin } from "./public-origin";

export const cloudMode = import.meta.env.MODE === "cloud";
export const privateOrigin = cloudMode ? tailnetOrigin(import.meta.env.VITE_OWNIO_CONSOLE_ORIGIN) : "";
export const apiOrigin = cloudMode ? privateOrigin + ":8443" : "http://127.0.0.1:8000";
