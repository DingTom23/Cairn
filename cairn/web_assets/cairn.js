"use strict";

const filter = document.querySelector("[data-filter]");
if (filter) {
    const issueLinks = [...document.querySelectorAll(".issue-link")];
    const empty = document.querySelector(".filter-empty");
    filter.addEventListener("input", () => {
        const query = filter.value.trim().toLocaleLowerCase();
        issueLinks.forEach((link) => {
            link.hidden = !link.textContent.toLocaleLowerCase().includes(query);
        });
        empty.hidden = !query || issueLinks.some((link) => !link.hidden);
    });
}

const stage = document.querySelector(".graph-stage");
if (stage) {
    const canvas = stage.querySelector("canvas");
    const context = canvas.getContext("2d");
    const nodes = new Map([...stage.querySelectorAll("[data-node]")].map((node) => [node.dataset.node, node]));
    const edges = [...stage.querySelector("template").content.querySelectorAll("[data-from]")];

    function drawEdges() {
        if (!context) return;
        const frame = stage.getBoundingClientRect();
        const scale = window.devicePixelRatio || 1;
        canvas.width = Math.ceil(frame.width * scale);
        canvas.height = Math.ceil(frame.height * scale);
        canvas.style.width = frame.width + "px";
        canvas.style.height = frame.height + "px";
        context.scale(scale, scale);
        const geometry = new Map([...nodes].map(([ref, node]) => [ref, node.getBoundingClientRect()]));
        edges.forEach(({dataset}, index) => {
            const source = geometry.get(dataset.from);
            const destination = geometry.get(dataset.to);
            const x = source.right - frame.left;
            const y = source.top + source.height / 2 - frame.top;
            const endX = destination.left - frame.left - 4;
            const endY = destination.top + destination.height / 2 - frame.top;
            const emphatic = nodes.get(dataset.to).classList.contains("downstream")
                && nodes.get(dataset.from).matches('[aria-current], .downstream');
            const bend = Math.max(20, (endX - x) * 0.46);
            context.strokeStyle = emphatic ? "#83e2c4" : "#68948e";
            context.fillStyle = context.strokeStyle;
            context.lineWidth = emphatic ? 2 : 1.25;
            context.shadowColor = "#83e2c4";
            context.shadowBlur = emphatic ? 6 : 0;
            context.setLineDash(dataset.cross ? [5, 4] : []);
            context.beginPath();
            context.moveTo(x, y);
            if (endX - x > source.width) {
                const bridgeY = 41 + index % 7;
                context.bezierCurveTo(x + 29, y, x + 18, bridgeY, x + 47, bridgeY);
                context.lineTo(endX - 47, bridgeY);
                context.bezierCurveTo(endX - 20, bridgeY, endX - 29, endY, endX, endY);
            } else {
                context.bezierCurveTo(x + bend, y, endX - bend, endY, endX, endY);
            }
            context.stroke();
            context.beginPath();
            context.moveTo(endX, endY);
            context.lineTo(endX - 7, endY - 4);
            context.lineTo(endX - 7, endY + 4);
            context.closePath();
            context.fill();
        });
    }

    new ResizeObserver(drawEdges).observe(stage);
    window.addEventListener("resize", drawEdges);
    drawEdges();
}
