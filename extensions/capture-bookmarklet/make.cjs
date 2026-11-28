// Prints the bookmarklet as one line (comments and line breaks removed), for the docs and a test.
const fs = require('fs');
const src = fs.readFileSync(__dirname + '/bookmarklet.js', 'utf8')
    .split('\n').filter((l) => !l.trim().startsWith('//')).map((l) => l.trim()).join(' ');
process.stdout.write('javascript:' + encodeURIComponent(src.replace(/\s+/g, ' ')).replace(/%20/g, ' ').replace(/%2C/g, ',').replace(/%3B/g, ';').replace(/%3A/g, ':').replace(/%3D/g, '=').replace(/%2F/g, '/').replace(/%3F/g, '?').replace(/%2B/g, '+').replace(/%24/g, '$').replace(/%40/g, '@'));
