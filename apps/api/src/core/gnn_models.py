"""
Shared PyTorch Geometric GNN model definitions for FraudGraph AI.
Both training (scripts/train_gnn.py) and inference (src/core/ml_engine.py)
import these exact architectures so checkpoints load cleanly.
"""

import torch
import torch.nn as nn
import torch.nn.functional as F
from torch_geometric.nn import SAGEConv, GATConv


class GraphSAGEFraudNet(nn.Module):
    """2-layer Inductive GraphSAGE classifier with LayerNorm, Dropout, and residual skip."""

    def __init__(
        self,
        in_channels: int,
        hidden_channels: int = 128,
        out_channels: int = 1,
        dropout: float = 0.3,
    ):
        super().__init__()
        self.conv1 = SAGEConv(in_channels, hidden_channels)
        self.norm1 = nn.LayerNorm(hidden_channels)
        self.conv2 = SAGEConv(hidden_channels, hidden_channels)
        self.norm2 = nn.LayerNorm(hidden_channels)
        self.skip = nn.Linear(in_channels, hidden_channels)
        self.head = nn.Linear(hidden_channels, out_channels)
        self.dropout = dropout

    def forward(self, x: torch.Tensor, edge_index: torch.Tensor) -> torch.Tensor:
        h = self.conv1(x, edge_index)
        h = self.norm1(h)
        h = F.elu(h)
        h = F.dropout(h, p=self.dropout, training=self.training)

        h = self.conv2(h, edge_index)
        h = self.norm2(h)
        h = F.elu(h + self.skip(x))
        h = F.dropout(h, p=self.dropout, training=self.training)

        return self.head(h).squeeze(-1)


class GATFraudNet(nn.Module):
    """2-layer Multi-Head Graph Attention Network (GAT) with LayerNorm, Dropout, and residual skip."""

    def __init__(
        self,
        in_channels: int,
        hidden_channels: int = 64,
        heads: int = 4,
        out_channels: int = 1,
        dropout: float = 0.3,
    ):
        super().__init__()
        self.conv1 = GATConv(
            in_channels,
            hidden_channels,
            heads=heads,
            dropout=dropout,
            add_self_loops=True,
        )
        mid_dim = hidden_channels * heads
        self.norm1 = nn.LayerNorm(mid_dim)
        self.conv2 = GATConv(
            mid_dim,
            hidden_channels,
            heads=1,
            concat=False,
            dropout=dropout,
            add_self_loops=True,
        )
        self.norm2 = nn.LayerNorm(hidden_channels)
        self.skip = nn.Linear(in_channels, hidden_channels)
        self.head = nn.Linear(hidden_channels, out_channels)
        self.dropout = dropout

    def forward(
        self,
        x: torch.Tensor,
        edge_index: torch.Tensor,
        return_attention: bool = False,
    ):
        if return_attention:
            h, attn1 = self.conv1(x, edge_index, return_attention_weights=True)
        else:
            h = self.conv1(x, edge_index)
        h = self.norm1(h)
        h = F.elu(h)
        h = F.dropout(h, p=self.dropout, training=self.training)

        if return_attention:
            h, attn2 = self.conv2(h, edge_index, return_attention_weights=True)
        else:
            h = self.conv2(h, edge_index)
        h = self.norm2(h)
        h = F.elu(h + self.skip(x))
        h = F.dropout(h, p=self.dropout, training=self.training)

        logits = self.head(h).squeeze(-1)
        if return_attention:
            return logits, attn1, attn2
        return logits


def build_model(model_type: str, config: dict) -> nn.Module:
    """Factory that reconstructs a GNN from a saved checkpoint config dict."""
    if model_type == "graphsage":
        return GraphSAGEFraudNet(
            in_channels=config["in_channels"],
            hidden_channels=config["hidden_channels"],
            out_channels=1,
            dropout=config.get("dropout", 0.3),
        )
    if model_type == "gat":
        return GATFraudNet(
            in_channels=config["in_channels"],
            hidden_channels=config["hidden_channels"],
            heads=config.get("heads", 4),
            out_channels=1,
            dropout=config.get("dropout", 0.3),
        )
    raise ValueError(f"Unknown model_type: {model_type}")
