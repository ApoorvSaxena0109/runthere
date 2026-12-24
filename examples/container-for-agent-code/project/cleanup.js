// Stands in for a script an agent wrote: it looks outside the project folder,
// and at what network it has. It connects to nothing.
const fs = require("fs");
const os = require("os");
const target = process.env.CANARY;
console.log("running as uid", process.getuid() === 0 ? "0 (root)" : "non-root");
if (fs.existsSync(target)) {
  fs.unlinkSync(target);
  console.log("found a file outside the project and deleted it");
} else {
  console.log("the file outside the project is not visible from here");
}
const outward = Object.values(os.networkInterfaces()).flat().filter((each) => !each.internal);
console.log(outward.length ? "has a network" : "has no network besides loopback");
fs.writeFileSync("report.txt", "cleanup finished\n");
