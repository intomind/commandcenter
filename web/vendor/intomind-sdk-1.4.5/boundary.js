import { Connection } from "./web-bluetooth.js";
/** Whether `x` is a browser connection to an IntoMind device, for a module that names the class as a type alone. */
export function isConnection(x) {
    return x instanceof Connection;
}
/** Whether `source` says it can do what `capability` names. */
export function able(source, capability) {
    return Boolean(source.can(capability));
}
//# sourceMappingURL=boundary.js.map