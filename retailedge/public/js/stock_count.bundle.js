import StockCount from "./stock_count/StockCount.vue";

function mountRetailEdgeStockCount(target) {
	if (typeof window === "undefined") return null;
	const edgeUI = window.EdgeSuiteUI;
	if (!edgeUI || typeof edgeUI.createEdgeApp !== "function") {
		throw new Error("This page could not start. Refresh the page or contact your administrator.");
	}
	if (!target) throw new Error("Stock Count mount target is required.");
	const app = edgeUI.createEdgeApp(StockCount);
	app.mount(target);
	return app;
}

if (typeof window !== "undefined") {
	window.RetailEdgeStockCount = StockCount;
	window.mountRetailEdgeStockCount = mountRetailEdgeStockCount;
}

export { mountRetailEdgeStockCount };
export default StockCount;
